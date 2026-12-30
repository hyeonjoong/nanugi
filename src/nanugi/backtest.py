"""How good are the predictions? Replays the merged work of a repository.

Every group of consecutive changes is treated as a list of tasks. The index is
built at the commit before the first of them, so nothing later is known.
"""
from __future__ import annotations

import math
import posixpath
import random
import re
from dataclasses import dataclass

from .git import Repo
from .predict import MAX_FILES, Index, overlap, shared_kind, words
from .tasks import Task

ROBOT = re.compile(r"^(bump|release|prepare|version|v?\d+\.\d+|chore\(deps|build\(deps|chore\(release|\[pre-commit|merge |revert|update dependency|start version)", re.I)


@dataclass
class Pair:
    risk: float
    truth: bool  # the two changes share a file, lock files and changelogs aside
    folder: bool  # baseline: the files named in the two tasks are in the same folder
    same_file: bool  # baseline: the two tasks list or name the same file
    title: float  # baseline: share of words the two titles have in common
    raw: float  # chance before the wording is taken into account
    wording: float
    group: int
    tips: tuple[str, str] | None = None


def history(repo: Repo, rev: str, limit: int) -> list[tuple[str, str, str, list[str], str | None]]:
    """(parent, id, title, files, branch tip) of each change on the main line, oldest first."""
    out = []
    for c in repo.log(rev, limit, "--first-parent", "-m"):
        title, tip = c.subject, None
        if len(c.parents) == 2 and re.match(r"Merge (pull request|branch|PR) ", title):
            lines = [s for s in c.body.splitlines() if s.strip()]
            if not title.startswith("Merge pull request") or not lines:
                continue
            title, tip = lines[0].strip(), c.parents[1]
        title = re.sub(r"\s*\(#\d+\)|\s*#\d+", "", title).strip()
        if c.parents and title and not ROBOT.match(title) and 0 < len(c.files) <= MAX_FILES:
            out.append((c.parents[0], c.sha, title, c.files, tip))
    return out[::-1]


def run(repo: Repo, rev: str = "HEAD", groups: int = 12, size: int = 8, name_one: bool = False, limit: int = 3000, on_task=None) -> list[Pair]:
    changes = history(repo, rev, limit)
    changes = changes[len(changes) // 4 :]  # the oldest quarter only serves as history
    if len(changes) < size:
        return []
    groups = min(groups, len(changes) // size)
    step = (len(changes) - size) / max(1, groups - 1)
    cache: dict = {}
    out = []
    for g in range(groups):
        chosen = changes[round(g * step) : round(g * step) + size]
        index = Index(repo, chosen[0][0], cache=cache)
        guesses, tasks = [], []
        for _, _, title, files, _ in chosen:
            named = []
            if name_one:  # as if the user had listed the most telling file, never a test or a changelog if there is another
                known = [f for f in files if f in index.files and not shared_kind(f)]
                known.sort(key=lambda f: (bool(re.search(r"(^|/)(tests?|docs?|__tests__)/|\.(md|rst|txt)$", f)), f))
                named = known[:1]
            tasks.append(Task(title, files=named))
            guesses.append(index.estimate(tasks[-1]))
            if on_task:
                on_task(guesses[-1], set(files))
        for i in range(size):
            for j in range(i + 1, size):
                fi, fj = ({f for f in chosen[k][3] if not shared_kind(f)} for k in (i, j))
                skip = {x.path for k in (i, j) for x in guesses[k] if shared_kind(x.path)}
                wi, wj = set(words(tasks[i].name)), set(words(tasks[j].name))
                pi, pj = (_known(tasks[k], guesses[k]) for k in (i, j))
                same = index.wording(tasks[i].text, tasks[j].text)
                risk = overlap(guesses[i], guesses[j], same, skip)[0]
                raw = 1 - math.prod(1 - t[0] for t in overlap(guesses[i], guesses[j], same, skip)[1])
                folder = bool({posixpath.dirname(p) for p in pi} & {posixpath.dirname(p) for p in pj})
                tips = (chosen[i][4], chosen[j][4])
                out.append(Pair(risk, bool(fi & fj), folder, bool(pi & pj), len(wi & wj) / max(1, len(wi | wj)), raw, same, g, tips if all(tips) else None))
    return out


def _known(task: Task, guess) -> set[str]:
    """The listed files, or the files named or defined in the text."""
    return set(task.files) or {g.path for g in guess if g.x.keys() & {"named", "symbol"}}


def score(pairs: list[Pair], chosen) -> dict[str, float]:
    tp = sum(1 for p in pairs if p.truth and chosen(p))
    said, real = sum(1 for p in pairs if chosen(p)), sum(p.truth for p in pairs)
    return {"kept_apart": said, "precision": tp / said if said else 0.0, "recall": tp / real if real else 0.0}


def brier(pairs: list[Pair], chance=None) -> float:
    return sum(((p.risk if chance is None else chance) - p.truth) ** 2 for p in pairs) / len(pairs)


def auc(pairs: list[Pair], value) -> float:
    """Chance that a pair that overlapped is ranked above one that did not. 0.5 is guessing."""
    yes, no = [value(p) for p in pairs if p.truth], [value(p) for p in pairs if not p.truth]
    if not yes or not no:
        return 0.5
    return sum((y > n) + (y == n) / 2 for y in yes for n in no) / (len(yes) * len(no))


def bins(pairs: list[Pair], edges=(0.1, 0.2, 0.35, 0.5, 0.7)) -> list[tuple[str, int, float, float]]:
    """(range, pairs, mean predicted, share that overlapped)."""
    out, low = [], 0.0
    for high in (*edges, 1.01):
        part = [p for p in pairs if low <= p.risk < high]
        if part:
            out.append((f"{low:.0%} to {min(high, 1):.0%}", len(part), sum(p.risk for p in part) / len(part), sum(p.truth for p in part) / len(part)))
        low = high
    return out


def spread(pairs: list[Pair], value, rounds: int = 400) -> tuple[float, float]:
    """95% interval from resampling whole groups, because pairs in one group share tasks."""
    by: dict = {}
    for p in pairs:
        by.setdefault(p.group, []).append(p)
    rnd, keys = random.Random(1), sorted(by, key=str)
    got = sorted(value([p for k in rnd.choices(keys, k=len(keys)) for p in by[k]]) for _ in range(rounds))
    return got[int(rounds * 0.025)], got[int(rounds * 0.975)]
