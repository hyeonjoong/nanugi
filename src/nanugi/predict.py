"""Which files will a task touch, and will two tasks touch the same one."""
from __future__ import annotations

import math
import posixpath
import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from . import model
from .code import JS, PY, Graph
from .git import Repo
from .tasks import Task

HISTORY = 1500  # commits read
MAX_FILES = 30  # a commit that touches more says little about what belongs together
PRIOR = 20  # shares are pulled toward zero by this many commits, so a short history proves little
MAX_SIZE = 500_000  # bytes, larger files are usually generated

LOCKS = set("""
bun.lock bun.lockb cargo.lock composer.lock flake.lock gemfile.lock go.sum npm-shrinkwrap.json package-lock.json pdm.lock pipfile.lock pnpm-lock.yaml
poetry.lock uv.lock yarn.lock
""".split())
CHANGELOG = re.compile(r"^(changes|changelog|history|news|release[-_]?notes)(\.(md|rst|txt|adoc))?$", re.I)
MIGRATION = re.compile(r"^(.*/)?(migrations|migrate|alembic/versions)/")
WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
STOP = set("""
a an and are as at be been but by can do does for from has have if in into is it its make more new no not of on or so some than that the then this to
use used uses using was we when where which will with add added adds fix fixes fixed update updates updated change changes changed remove removes
removed allow support should
""".split())


def shared_kind(path: str) -> str | None:
    """Files that every task adds a line to, best left to whoever merges."""
    name = posixpath.basename(path)
    if name.lower() in LOCKS:
        return "lock file"
    return "changelog" if CHANGELOG.match(name) else None


def words(text: str) -> list[str]:
    out = []
    for w in WORD.findall(text):
        w = w.lower()
        if len(w) < 2 or w in STOP:
            continue
        for end in ("ing", "ed", "es", "s"):
            if w.endswith(end) and len(w) - len(end) >= 4 - (end == "s"):
                w = w[: -len(end)]
                break
        out.append(w.rstrip("e") if len(w) > 4 else w)
    return out


def test_stem(path: str) -> str | None:
    """The name of what a test file tests, or None for other files."""
    name = posixpath.basename(path)
    stem = name.split(".")[0]
    if stem.startswith("test_"):
        return stem[5:]
    if stem.endswith("_test"):
        return stem[:-5]
    if re.search(r"\.(test|spec|e2e)\.\w+$", name) or re.search(r"(^|/)(tests?|__tests__)/", path) and path.endswith(JS):
        return stem
    return None


@dataclass
class Guess:
    path: str
    p: float
    why: str
    x: dict[str, float]


class Index:
    """Everything known about a repository at one commit."""

    def __init__(self, repo: Repo, rev: str = "HEAD", history: int = HISTORY, cache: dict | None = None):
        self.rev = repo.commit(rev)
        self.files = repo.files(self.rev)
        src = {p: b for p, (b, size) in self.files.items() if size <= MAX_SIZE and (p.endswith(PY + JS) and ".min." not in p or posixpath.basename(p) == "package.json")}
        cache = {} if cache is None else cache
        blobs = cache.setdefault("blobs", {})
        blobs.update(repo.blobs(sorted({b for b in src.values() if b not in blobs})))
        self.graph = Graph({p: blobs[b] for p, b in src.items()}, cache.setdefault("parsed", {}), src)
        self.commits = [c for c in repo.log(self.rev, history, "--no-merges") if c.parents and 0 < len(c.files) <= MAX_FILES]
        self.count: Counter[str] = Counter()
        self.by_file: dict[str, set[int]] = defaultdict(set)
        for i, c in enumerate(self.commits):
            for f in set(c.files):
                self.count[f] += 1
                self.by_file[f].add(i)
        self.often = {f: n / (len(self.commits) + PRIOR) for f, n in self.count.items() if f in self.files}
        self._names: dict[str, list[str]] = defaultdict(list)
        self._stems: dict[str, tuple[str, ...]] = {}
        self._tests: dict[str, list[str]] = defaultdict(list)
        seen: Counter[str] = Counter()
        for f in self.files:
            self._names[posixpath.basename(f)].append(f)
            stem = posixpath.basename(f).split(".")[0]
            if stem in ("index", "__init__", "main", "mod"):
                stem = posixpath.basename(posixpath.dirname(f))
            self._stems[f] = tuple(sorted(set(words(test_stem(f) or stem))))
            seen.update(self._stems[f])
            if test_stem(f):
                self._tests[test_stem(f).strip("_").lower()].append(f)
        total = len(self.files) or 1
        self._weight = {w: math.log(1 + total / n) for w, n in seen.items()}
        said: Counter[str] = Counter()
        self._said = []
        for c in self.commits:
            bag = set(words(c.subject))
            self._said.append(bag)
            said.update(bag)
        self._idf = {w: math.log(1 + len(self.commits) / n) for w, n in said.items()}
        self._where: dict[str, list[int]] = defaultdict(list)
        for i, bag in enumerate(self._said):
            for w in bag:
                self._where[w].append(i)

    def together(self, a: str, b: str) -> tuple[int, int]:
        """(commits that changed both, commits that changed a)."""
        return len(self.by_file[a] & self.by_file[b]) if a in self.by_file and b in self.by_file else 0, self.count[a]

    def match(self, pattern: str) -> list[str]:
        pattern = pattern.replace("\\", "/").removeprefix("./")
        if pattern in ("", "."):
            return list(self.files)
        if pattern in self.files:
            return [pattern]
        if pattern.endswith("/") or not re.search(r"[*?]", pattern) and any(f.startswith(pattern + "/") for f in self.files):
            pattern = pattern.rstrip("/") + "/**"
        rx = re.compile(_glob(pattern))
        return [f for f in self.files if rx.fullmatch(f)]

    def absent(self, task: Task) -> list[str]:
        """What the task lists and the commit does not have: new files, misspelled ones, and patterns that match nothing."""
        return [f for f in task.files if not self.match(f)]

    def _similar(self, text: str) -> tuple[dict[str, float], dict[str, int], int]:
        """Files changed by the past commits whose subject is closest to the text."""
        bag = {w for w in words(text) if w in self._idf}
        if not bag:
            return {}, {}, 0
        size = math.sqrt(sum(self._idf[w] ** 2 for w in bag))
        dot: dict[int, float] = defaultdict(float)
        for w in bag:
            for i in self._where[w]:
                dot[i] += self._idf[w] ** 2
        sims = [(d / size / math.sqrt(sum(self._idf[w] ** 2 for w in self._said[i])), -i) for i, d in dot.items()]
        best = [(s, -i) for s, i in sorted(sims, reverse=True)[:10] if s >= 0.2]
        score, n = defaultdict(float), Counter()
        for s, i in best:
            for f in set(self.commits[i].files) & self.files.keys():
                score[f] += s
                n[f] += 1
        total = (sum(s for s, _ in best) + 0.5) * (1 + PRIOR / len(self.commits))
        return {f: v / total for f, v in score.items()}, n, len(best)

    def wording(self, a: str, b: str) -> float:
        """How alike two texts are, 0 to 1. Words that are rare in the history count more."""
        x, y = set(words(a)), set(words(b))
        top = max(self._idf.values(), default=1.0)

        def size(bag):
            return sum(self._idf.get(w, top) ** 2 for w in bag)

        return size(x & y) / math.sqrt(size(x) * size(y)) if x & y else 0.0

    def estimate(self, task: Task) -> list[Guess]:
        """Files the task may touch, most likely first."""
        x: dict[str, dict[str, float]] = defaultdict(dict)
        why: dict[str, dict[str, str]] = defaultdict(dict)

        def put(f, key, value, reason):
            if value > x[f].get(key, 0):
                x[f][key], why[f][key] = value, reason

        for pattern in task.files:
            hits = self.match(pattern)
            for f in hits:
                put(f, "listed", 1.0 if len(hits) <= 5 else 0.7, "listed in the task")
            if not hits and not re.search(r"[*?]", pattern):  # [ is part of a name, as in app/[id]/page.tsx
                put(pattern.replace("\\", "/").removeprefix("./"), "listed", 1.0, "listed in the task, does not exist yet")
        text = task.text
        tokens = set(re.findall(r"[\w./\\@-]+", text))
        tokens |= {m.group() for t in tokens if (m := re.match(r".*[\x00-\x7f]", t))}  # Korean and Japanese attach particles, as in "cart.py를"
        for token in tokens:
            token = token.replace("\\", "/").strip(".-").removeprefix("./")
            hits = [token] if token in self.files else []
            if not hits and "." in token:
                base = posixpath.basename(token)
                hits = [f for f in self._names.get(base, []) if f == token or f.endswith("/" + token)]
                if not hits and re.fullmatch(r"\w+(\.\w+)+", token):
                    path = token.replace(".", "/")
                    hits = [f for f in self.files if ("/" + f).endswith(("/" + path + ".py", "/" + path + "/__init__.py"))]
            for f in hits if len(hits) <= 5 else []:
                put(f, "named", 1 / len(hits), "named in the task")
        quoted = set(re.findall(r"[A-Za-z_$][\w$]*", " ".join(re.findall(r"`([^`\n]+)`", text))))
        found = {*re.findall(r"[A-Za-z_$][\w$]*", text), *re.findall(r"[A-Za-z_$][A-Za-z0-9_$]*", text)}
        idents = quoted | {t for t in found if "_" in t.strip("_") or re.search(r"[a-z][A-Z]", t)} | set(re.findall(r"([A-Za-z_$][\w$]*)\(", text))
        for name in idents:
            homes = [f for f in self.graph.defs.get(name, ()) if not test_stem(f)]
            for f in homes if len(homes) <= 5 else []:
                put(f, "symbol", 1 / len(homes), f"defines {name}")
        bag = set(words(text))
        for f, stem in self._stems.items():
            hit = sum(self._weight[w] for w in stem if w in bag)
            if hit:
                whole = sum(self._weight[w] for w in stem)
                put(f, "words", hit / whole * min(1, hit / 5), "its name matches the wording")
        score, n, of = self._similar(text)
        for f, s in score.items():
            put(f, "similar", s, f"changed in {n[f]} of the {of} past commits with the closest wording")
        rough = {"listed": 1, "named": 1, "symbol": 0.8, "words": 0.5, "similar": 0.8}
        seeds = sorted(((max(rough[k] * v for k, v in d.items()), f) for f, d in x.items()), key=lambda s: (-s[0], s[1]))[:5]
        for w, s in seeds:
            if w < 0.2:
                continue
            mates = Counter(f for i in self.by_file.get(s, ()) for f in set(self.commits[i].files))
            for f, both in mates.items():
                if f != s and f in self.files and both >= 2:
                    put(f, "together", w * both / (self.count[s] + 2), f"changed in {both} of the {self.count[s]} commits that changed {s}")
            stem = posixpath.basename(s).split(".")[0].strip("_").lower()
            for f in self._tests.get(stem, []) if not test_stem(s) else []:
                put(f, "test", w, f"tests {s}")
            for f in self.graph.importers.get(s, ()):
                put(f, "import", w, f"imports {s}")
            for f in self.graph.imports.get(s, ()):
                put(f, "import", w, f"is imported by {s}")
        for f, share in self.often.items():
            if share >= 0.02 or f in x:
                put(f, "often", math.sqrt(share), f"changed in {self.count[f]} of the last {len(self.commits)} commits, whatever the task")
        home = {posixpath.dirname(s): w for w, s in reversed(seeds) if w >= 0.2}
        out = []
        for f, d in x.items():
            if posixpath.dirname(f) in home:
                d["folder"] = home[posixpath.dirname(f)]
            z = {k: model.FILE[k] * v for k, v in d.items()}
            p = _sigmoid(model.FILE["bias"] + sum(z.values()))
            if "listed" in d:
                p = max(p, 0.95 if d["listed"] == 1 else 0.6)
            told = max((k for k in z if k != "folder"), key=z.get, default=None)
            out.append(Guess(f, p, why[f][told] if told else "", d))
        return sorted(out, key=lambda g: (-g.p, g.path))


def _glob(pattern: str) -> str:
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        else:
            c = pattern[i]
            out, i = out + {"*": "[^/]*", "?": "[^/]"}.get(c, re.escape(c)), i + 1
    return out


def covers(pattern: str, path: str) -> bool:
    """Is path what the pattern names: the file itself, something in that folder, or a match."""
    return pattern == "." or path == pattern or path.startswith(pattern.rstrip("/") + "/") or bool(re.fullmatch(_glob(pattern), path))


def _sigmoid(z: float) -> float:
    return 1 / (1 + math.exp(-max(-30.0, min(30.0, z))))


def overlap(a: list[Guess], b: list[Guess], wording: float = 0.0, skip=frozenset()) -> tuple[float, list[tuple[float, Guess, Guess]]]:
    """Chance that both tasks change one file, and the files behind it."""
    other = {g.path: g for g in b}
    both = [(g.p * other[g.path].p, g, other[g.path]) for g in a if g.path in other and g.path not in skip]
    none = 1.0
    for p, _, _ in both:
        none *= 1 - p
    raw = min(max(1 - none, 1e-6), 1 - 1e-6)
    known = all(any("listed" in g.x for g in side) for side in (a, b))
    scale, same, shift = model.PAIR["listed" if known else "text"]
    return _sigmoid(scale * math.log(raw / (1 - raw)) + same * wording + shift), sorted(both, key=lambda t: (-t[0], t[1].path))
