import time

import pytest

from nanugi.code import Graph, javascript, python


def test_python_names_and_imports():
    defs, imports = python("import os.path\nfrom . import b\nfrom ..c import D as E\nLIMIT = 3\nclass K:\n    def m(self): pass\n")
    assert defs == {"LIMIT", "K", "m"}
    assert imports == [(0, "os.path", ()), (1, "", ("b",)), (2, "c", ("D",))]


@pytest.mark.parametrize("src", ["def broken(:\n", "x = '\0'", "(" * 5000])
def test_python_that_does_not_parse_is_ignored(src):
    assert python(src) == (set(), [])


def test_javascript_imports():
    src = """
    import a from './a'
    import {
      b,
    } from "./b"
    import './side'
    export * from './c'
    const d = require('./d'), e = await import("./e")
    // import x from './comment'
    /* require('./block') */
    const s = "import y from './string'"
    const t = `import z from './template' ${require('./inside')} from './after'`
    const r = /require('.\\/regex')["'`]/.test(s)
    const half = 4 / 2 / require('./division')
    """
    assert javascript(src)[1] == ["./a", "./b", "./side", "./c", "./d", "./e", "./inside", "./division"]


def test_javascript_names():
    src = "export const one = 1\nfunction two() {}\nclass Three {}\nexport type Four = {}\n// function five() {}\nconst six = 'class Seven {}'\n"
    assert javascript(src)[0] == {"one", "two", "Three", "Four"}


@pytest.mark.parametrize("src", ["`${`${`", "'open", "/* open", "a / b", "`${{}}` + '}'", "}}}}"])
def test_javascript_copes_with_odd_text(src):
    assert javascript(src) == (set(), [])


def test_python_graph():
    g = Graph({
        "src/app/__init__.py": "from .core import App\nfrom . import util\n",
        "src/app/core.py": "from .util import helper\nclass App: pass\n",
        "src/app/util.py": "import json\ndef helper(): pass\n",
        "src/app/sub/__init__.py": "",
        "src/app/sub/deep.py": "from ..core import App\nfrom ...outside import x\n",
        "tests/test_app.py": "from app import App\nimport app.util\n",
    })
    assert g.imports["src/app/core.py"] == {"src/app/util.py"}
    assert g.imports["src/app/sub/deep.py"] == {"src/app/core.py"}
    assert g.imports["tests/test_app.py"] == {"src/app/__init__.py", "src/app/core.py", "src/app/util.py"}
    assert g.importers["src/app/util.py"] == {"src/app/__init__.py", "src/app/core.py", "tests/test_app.py"}
    assert g.defs["App"] == {"src/app/core.py"}


def test_javascript_graph():
    g = Graph({
        "packages/a/package.json": '{"name": "@x/a"}', "packages/a/src/index.ts": "export * from './thing.js'", "packages/a/src/thing.ts": "",
        "packages/b/src/main.tsx": "import { t } from '@x/a'\nimport r from 'react'\nimport u from './util'", "packages/b/src/util/index.ts": "", "bad/package.json": "{",
    })
    assert g.imports["packages/a/src/index.ts"] == {"packages/a/src/thing.ts"}
    assert g.imports["packages/b/src/main.tsx"] == {"packages/a/src/index.ts", "packages/b/src/util/index.ts"}


@pytest.mark.parametrize("src", ["(/[" * 20_000, "function" + " " * 200_000, "`${" * 60_000, "'" * 200_000, "\n" * 200_000])
def test_odd_javascript_is_read_quickly(src):
    start = time.process_time()
    javascript(src)
    assert time.process_time() - start < 5


def test_javascript_generators():
    assert javascript("function* one() {}\nfunction *two() {}\nfunction*three() {}\n")[0] == {"one", "two", "three"}
