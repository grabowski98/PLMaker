# PLMaker - straznicy zgodnosci z Pythonem 3.14 (openATV 8.0.1) bez importu PLMaker (AST i kompilacja).
# Na dekoderze: brak modulow crypt i py_compile, SyntaxWarning przy kompilacji .py konczy sie w logu Enigmy.
import ast
import pathlib
import warnings

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "PLMaker"

# usuniete w 3.12-3.13 (PEP 594, distutils/imp) albo nieobecne w obrazie openATV 8.0.1
REMOVED = {"crypt", "imp", "asyncore", "asynchat", "smtpd", "cgi", "cgitb", "telnetlib", "pipes", "distutils",
           "nntplib", "audioop", "aifc", "chunk", "imghdr", "sndhdr", "mailcap", "msilib", "nis", "ossaudiodev",
           "spwd", "sunau", "uu", "xdrlib", "lib2to3", "pkg_resources", "py_compile", "compileall"}
# usuniete albo zmienione API (3.12-3.14)
REMOVED_ATTRS = {"wrap_socket": "ssl", "getdefaultlocale": "locale", "utcnow": "datetime",
                 "utcfromtimestamp": "datetime", "URLopener": "urllib", "FancyURLopener": "urllib",
                 "find_loader": "pkgutil", "get_loader": "pkgutil", "setDaemon": None, "isSet": None,
                 "currentThread": "threading", "activeCount": "threading"}


def _sources():
    for path in sorted(SRC.rglob("*.py")):
        yield path, path.read_text(encoding="utf-8")


def test_sources_compile_without_warnings():
    bad = []
    for path, text in _sources():
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            try:
                compile(text, str(path), "exec")
            except (SyntaxError, SyntaxWarning, DeprecationWarning) as exc:
                bad.append("%s: %s" % (path.name, exc))
    assert not bad, bad


def test_no_removed_modules():
    bad = []
    for path, text in _sources():
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module or ""]
            else:
                continue
            for name in names:
                if name.split(".")[0] in REMOVED:
                    bad.append("%s:%d %s" % (path.name, node.lineno, name))
    assert not bad, bad


def test_no_removed_api():
    bad = []
    for path, text in _sources():
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Attribute) and node.attr in REMOVED_ATTRS:
                owner = REMOVED_ATTRS[node.attr]
                base = ast.unparse(node.value)
                if owner is None or base.split(".")[0] == owner or base == owner:
                    bad.append("%s:%d %s" % (path.name, node.lineno, ast.unparse(node)))
    assert not bad, bad


def test_no_flow_jump_in_finally():
    # Python 3.14 (PEP 765): return/break/continue w finally -> SyntaxWarning (na 3.13 kompilacja milczy)
    bad = []
    for path, text in _sources():
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.Try) or not node.finalbody:
                continue
            for stmt in node.finalbody:
                bad.extend("%s:%d" % (path.name, n) for n in _jumps(stmt, False))
    assert not bad, bad


def _jumps(node, in_loop):
    """Linie return (i break/continue spoza petli lezacej w finally); funkcje zagniezdzone pomijane."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
        return []
    if isinstance(node, ast.Return) or (isinstance(node, (ast.Break, ast.Continue)) and not in_loop):
        return [node.lineno]
    loop = in_loop or isinstance(node, (ast.For, ast.While, ast.AsyncFor))
    out = []
    for child in ast.iter_child_nodes(node):
        out.extend(_jumps(child, loop))
    return out
