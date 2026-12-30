"""What a source file defines and imports. Files are parsed, never run."""
from __future__ import annotations

import ast
import json
import posixpath
import re
import warnings
from collections import defaultdict

PY = (".py", ".pyi")
JS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")


def python(src: str) -> tuple[set[str], list[tuple[int, str, tuple[str, ...]]]]:
    """Names defined, and imports as (level, module, names)."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(src)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return set(), []
    defs, imports = set(), []
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defs.add(n.name)
        elif isinstance(n, ast.Import):
            imports += [(0, a.name, ()) for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            imports.append((n.level, n.module or "", tuple(a.name for a in n.names)))
    for n in tree.body:
        if isinstance(n, ast.Assign):
            defs |= {t.id for t in n.targets if isinstance(t, ast.Name)}
    return defs, imports


_STOP = re.compile(r"""['"`/{}]""")
_STRING = {"'": re.compile(r"(?:[^\\\n']|\\.)*", re.S), '"': re.compile(r'(?:[^\\\n"]|\\.)*', re.S)}
_BEFORE_IMPORT = re.compile(r"(?:\bfrom|\bimport|\brequire\s*\(|\bimport\s*\()\s*$")
_BEFORE_REGEX = re.compile(r"(?:^|[(,=:\[!&|?{};+*%~^<>-]|\b(?:return|typeof|case|in|of|do|else|void|delete))\s*$")
_JS_DEF = re.compile(r"\b(?:function\s*\*\s*|(?:function|class|interface|enum)\s+)([A-Za-z_$][\w$]*)|\bexport\s+(?:declare\s+)?(?:const|let|var|type)\s+([A-Za-z_$][\w$]*)")


def javascript(src: str) -> tuple[set[str], list[str]]:
    """Names defined, and imported module strings. Comments, strings and regular expressions are skipped."""
    code, imports, i, n = [], [], 0, len(src)
    braces: list[int] = []  # open braces inside each ${ } of a template string
    in_template = False

    def tail() -> str:
        return "".join(code[-4:])[-40:]

    while i < n:
        if in_template:
            m = re.compile(r"\\.|`|\$\{", re.S).search(src, i)
            if not m:
                break
            i = m.end()
            if m.group() == "`":
                in_template = False
            elif m.group() == "${":
                braces.append(0)
                in_template = False
            continue
        m = _STOP.search(src, i)
        if not m:
            code.append(src[i:])
            break
        code.append(src[i : m.start()])
        c, i = m.group(), m.end()
        if c in "'\"":
            end = _STRING[c].match(src, i).end()
            if src[end : end + 1] == c:
                if _BEFORE_IMPORT.search(tail()):
                    imports.append(src[i:end])
                end += 1
            code.append('""')
            i = end
        elif c == "`":
            code.append('""')
            in_template = True
        elif c == "/":
            if src[i : i + 1] == "/":
                end = src.find("\n", i)
                i = n if end < 0 else end
            elif src[i : i + 1] == "*":
                end = src.find("*/", i + 1)
                i = n if end < 0 else end + 2
                code.append(" ")
            else:
                r = re.compile(r"(?:[^\\/\[\n]|\\.|\[(?:[^\]\\\n]|\\.){0,300}\])+/[a-z]*").match(src, i) if _BEFORE_REGEX.search(tail()) else None
                code.append('""' if r else "/")
                i = r.end() if r else i
        else:
            if braces:
                if c == "}" and braces[-1] == 0:
                    braces.pop()
                    in_template = True
                    continue
                braces[-1] += 1 if c == "{" else -1
            code.append(c)
    return {a or b for a, b in _JS_DEF.findall("".join(code))}, imports


class Graph:
    """defs: name to files that define it. imports: file to files it imports."""

    def __init__(self, sources: dict[str, str], cache: dict | None = None, ids: dict[str, str] | None = None):
        cache = {} if cache is None else cache
        self.defs: dict[str, set[str]] = defaultdict(set)
        self.imports: dict[str, set[str]] = defaultdict(set)
        self.importers: dict[str, set[str]] = defaultdict(set)
        self._files = set(sources)
        self._modules: dict[str, str] = {}
        self._packages: dict[str, str] = {}
        parsed = {}
        for path, src in sources.items():
            key = (ids or {}).get(path), posixpath.splitext(path)[1]
            if path.endswith("package.json"):
                self._package(path, src)
                continue
            if key[0] is None or key not in cache:
                cache[key] = python(src) if path.endswith(PY) else javascript(src)
            parsed[path] = cache[key]
            for name in parsed[path][0]:
                self.defs[name].add(path)
            if path.endswith(PY):
                self._module(path)
        names = {}  # what a package's __init__ hands on: (init, name) to file
        for path, (_, imps) in parsed.items():
            if path.endswith("__init__.py"):
                for level, module, items in imps:
                    for item in items:
                        for target in self._python(path, level, module, (item,)):
                            names[path, item] = target
        for path, (_, imps) in parsed.items():
            if path.endswith(PY):
                found = set()
                for level, module, items in imps:
                    for item in items or ("",):
                        for target in self._python(path, level, module, (item,) if item else ()):
                            found |= {target, names.get((target, item), target)}
            else:
                found = {t for t in (self._javascript(path, s) for s in imps) if t}
            self.imports[path] = found - {path}
            for t in self.imports[path]:
                self.importers[t].add(path)

    def _package(self, path, src):
        try:
            name = json.loads(src).get("name")
        except (ValueError, AttributeError, RecursionError):
            return
        if isinstance(name, str):
            self._packages[name] = posixpath.dirname(path)

    def _module(self, path):
        parts = posixpath.splitext(path)[0].split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        # A folder without __init__.py, such as src or lib, may be a source root.
        self._modules.setdefault(".".join(parts), path)
        for k in range(1, len(parts)):
            if "/".join(parts[:k]) + "/__init__.py" in self._files:
                break
            self._modules.setdefault(".".join(parts[k:]), path)

    def _python(self, path, level, module, items) -> set[str]:
        if level:
            base = path.split("/")[:-1]
            base = base[: len(base) - (level - 1)] if level > 1 else base
            full = "/".join(base + (module.split(".") if module else []))

            def find(m):
                return next((p for p in (m + ".py", m + "/__init__.py", m + ".pyi") if p in self._files), None)

            subs, own = [find(posixpath.join(full, i)) for i in items], find(full)
        else:
            subs, own = [self._modules.get(f"{module}.{i}") for i in items], self._modules.get(module)
        return {p for p in ([s or own for s in subs] or [own]) if p}

    def _javascript(self, path, spec) -> str | None:
        if spec.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(path), spec))
        elif spec in self._packages:
            base = self._packages[spec]
            return next((p for d in ("src/index", "index") for e in JS if (p := posixpath.join(base, d) + e) in self._files), None)
        else:
            return None
        stem, ext = posixpath.splitext(base)
        tries = [base, *(base + e for e in JS), *(posixpath.join(base, "index") + e for e in JS)]
        if ext in (".js", ".mjs", ".cjs", ".jsx"):  # TypeScript sources are imported under their compiled name
            tries += [stem + e for e in JS]
        return next((t for t in tries if t in self._files), None)
