"""From guesses to waves, and from waves to a brief for each agent."""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

from .git import NanugiError
from .predict import MIGRATION, Guess, Index, covers, overlap, shared_kind
from .tasks import Task

APART = 0.2  # pairs at or above this risk are kept in different waves
OWN = 0.3  # files at or above this chance are given to the task


@dataclass
class Pair:
    a: str
    b: str
    risk: float
    why: list[str]
    apart: bool
    links: list[tuple[str, str, str]] = field(default_factory=list)  # (task that imports, its file, the other task's file)


@dataclass
class Plan:
    rev: str
    tasks: list[Task]
    guesses: dict[str, list[Guess]]
    pairs: list[Pair]
    waves: list[list[str]]
    agents: int
    owns: dict[str, list[str]]
    shared: list[str]
    commits: int
    threshold: float
    absent: list[tuple[str, str]] = field(default_factory=list)  # (task, what it lists and the commit does not have)

    def task(self, id: str) -> Task:
        return next(t for t in self.tasks if t.id == id)

    def wave(self, id: str) -> int:
        return next(i for i, w in enumerate(self.waves) if id in w)


def clean(s: str) -> str:
    """File names come from the repository, so control characters are shown, not sent to the terminal or an agent."""
    return "".join(c if c.isprintable() or c == "\t" or unicodedata.category(c) == "Zs" else f"\\x{ord(c):02x}" for c in s)


def compare(a: Task, b: Task, ga: list[Guess], gb: list[Guess], index: Index, threshold: float) -> Pair:
    listed = [{g.path for g in side if "listed" in g.x} for side in (ga, gb)]
    skip = {g.path for g in (*ga, *gb) if shared_kind(g.path)} - (listed[0] & listed[1])
    same = index.wording(a.text, b.text)
    risk, both = overlap(ga, gb, same, skip)
    why = []
    for p, x, y in both[:3]:
        if p >= 0.03:
            why.append(f"{x.path}: {a.name}, {x.why}. {b.name}, {y.why}")
    sure = [[g.path for g in side if g.p >= 0.5 and g.path not in skip][:5] for side in (ga, gb)]
    mates = []
    for f in sure[0]:
        for g in sure[1]:
            n, of = index.together(f, g)
            if f not in sure[1] and g not in sure[0] and n >= 3 and n / of >= 0.3:
                mates.append((n / of, f"{f} and {g} changed together in {n} of the {of} commits that changed {f}"))
    why += [text for _, text in sorted(mates, reverse=True)[:2]]
    if not why and same >= 0.3:
        why.append("the two descriptions use much of the same wording")
    new = [(p, q) for p in a.files for q in b.files if covers(p, q) or covers(q, p)]  # also files that do not exist yet
    if new and not listed[0] & listed[1]:
        why.insert(0, f"{a.name} lists {new[0][0]} and {b.name} lists {new[0][1]}")
    apart = risk >= threshold or bool(new) or bool(listed[0] & listed[1] - skip)
    if all(re.search(r"\bmigrations?\b", t.text, re.I) or any(MIGRATION.match(p) for p in s) for t, s in ((a, sure[0]), (b, sure[1]))) and any(MIGRATION.match(f) for f in index.files):
        why.insert(0, "both may add a database migration, and those must be in order")
        apart = True
    if apart and not why:
        why.append("no single file stands out, but several small chances add up")
    links = [(a.id, f, g) for f in sure[0] for g in sure[1] if g in index.graph.imports.get(f, ())]
    links += [(b.id, g, f) for f in sure[0] for g in sure[1] if f in index.graph.imports.get(g, ())]
    return Pair(a.id, b.id, risk, why, apart, links)


def lengths(tasks: list[Task]) -> dict[str, float]:
    """Minutes for each task. A missing one gets the median of the others, or 1 if none was given."""
    given = [t.minutes for t in tasks if t.minutes]
    usual = median(given) if given else 1.0
    return {t.id: t.minutes or usual for t in tasks}


def chain(tasks: list[Task]) -> list[str]:
    """The longest run of tasks that must follow each other."""
    size, best = lengths(tasks), {}
    todo = list(tasks)
    while todo:
        for t in [t for t in todo if all(a in best for a in t.after)]:
            before = max((best[a] for a in t.after), key=lambda c: sum(size[i] for i in c), default=[])
            best[t.id] = [*before, t.id]
            todo.remove(t)
    return max(best.values(), key=lambda c: sum(size[i] for i in c))


def schedule(tasks: list[Task], apart: set[frozenset[str]], agents: int | None = None) -> list[list[str]]:
    """Waves in which no two tasks are in apart. Tasks that hold up the most work go first."""
    size, order = lengths(tasks), {t.id: n for n, t in enumerate(tasks)}
    behind: dict[str, float] = {}  # minutes of the longest chain that starts here
    later = {t.id: [u.id for u in tasks if t.id in u.after] for t in tasks}
    while len(behind) < len(tasks):
        for i in reversed(order):
            if i not in behind and all(j in behind for j in later[i]):
                behind[i] = size[i] + max((behind[j] for j in later[i]), default=0)

    waves, done = [], set()
    while len(done) < len(tasks):
        ready = [t.id for t in tasks if t.id not in done and set(t.after) <= done]
        clash = {i: sum(frozenset((i, j)) in apart for j in ready) for i in ready}
        wave: list[str] = []
        for i in sorted(ready, key=lambda i: (-behind[i], clash[i], order[i])):
            if (agents is None or len(wave) < agents) and not any(frozenset((i, j)) in apart for j in wave):
                wave.append(i)
        waves.append(sorted(wave, key=order.get))
        done |= set(wave)
    return waves


def before(tasks: list[Task]) -> dict[str, set[str]]:
    """Every task that must be finished first, directly or not."""
    out: dict[str, set[str]] = {}
    while len(out) < len(tasks):
        for t in tasks:
            if t.id not in out and all(a in out for a in t.after):
                out[t.id] = set(t.after).union(*(out[a] for a in t.after))
    return out


def total(waves: list[list[str]], size: dict[str, float]) -> float:
    return sum(max(size[i] for i in w) for w in waves)


def make(tasks: list[Task], index: Index, agents: int | None = None, threshold: float = APART) -> Plan:
    guesses = {t.id: index.estimate(t) for t in tasks}
    pairs = [compare(a, b, guesses[a.id], guesses[b.id], index, threshold) for n, a in enumerate(tasks) for b in tasks[n + 1 :]]
    apart = {frozenset((p.a, p.b)) for p in pairs if p.apart}
    size = lengths(tasks)
    waves = schedule(tasks, apart, agents)
    for n in range(1, max(map(len, waves))):  # the fewest agents that finish as early
        fewer = schedule(tasks, apart, n)
        if total(fewer, size) <= total(waves, size):
            waves = fewer
            break
    listed = {g.path for side in guesses.values() for g in side if "listed" in g.x}
    shared = sorted({g.path for side in guesses.values() for g in side if g.p >= 0.05 and shared_kind(g.path)} - listed)
    owns: dict[str, list[str]] = {t.id: [] for t in tasks}
    for wave in waves:
        best: dict[str, tuple[float, str]] = {}
        for i in wave:
            for g in guesses[i]:
                if g.p >= OWN and g.path not in shared and g.p > best.get(g.path, (0, ""))[0]:
                    best[g.path] = (g.p, i)
        for f, (_, i) in best.items():
            owns[i].append(f)
    return Plan(index.rev, tasks, guesses, pairs, waves, max(map(len, waves)), owns, shared, len(index.commits), threshold, [(t.id, f) for t in tasks for f in index.absent(t)])


def missing(pattern: str) -> str:
    """Why a listed file or pattern was not found."""
    if re.search(r"\{[^{}]*,[^{}]*\}", pattern):
        return "matches no file. Write one pattern for each choice, {a,b} is not understood"
    return "matches no file" if re.search(r"[*?]", pattern) else "not there. Fine if the task creates it, otherwise check the spelling"


def area(plan: Plan, id: str) -> list[str]:
    """What the task lists, and the expected files that this does not cover already. A folder stays one line."""
    listed = plan.task(id).files
    return sorted({*listed, *(f for f in plan.owns[id] if not any(covers(p, f) for p in listed))})


def _count(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _num(v: float) -> str:
    return f"{v:.0f}" if v == int(v) or v >= 10 else f"{v:.1f}"


def summary(plan: Plan) -> list[str]:
    size, given = lengths(plan.tasks), [t for t in plan.tasks if t.minutes]
    one, many = sum(size.values()), total(plan.waves, size)
    path = chain(plan.tasks)
    names = ", then ".join(plan.task(i).name for i in path)
    out = []
    if given:
        out.append(f"Time: {_num(many)} minutes in waves, {_num(one)} one after another. At best {1 - many / one:.0%} less.")
        if len(given) < len(plan.tasks):
            out.append(f"Minutes are missing for {_count(len(plan.tasks) - len(given), 'task')}. The median of the others was used.")
        if len(path) > 1:
            out.append(f"Longest chain: {names} ({_num(sum(size[i] for i in path))} minutes). No number of agents is faster than that.")
    else:
        out.append(f"Time: {_count(len(plan.waves), 'round')} instead of {len(plan.tasks)}, if all tasks take equally long. Add minutes to the tasks for a better estimate.")
        if len(path) > 1:
            out.append(f"Longest chain: {names}. No number of agents needs fewer than {len(path)} rounds.")
    out.append("This leaves out merging, review and rework.")
    wave = {i: n for n, w in enumerate(plan.waves) for i in w}
    side = [p for p in plan.pairs if wave[p.a] == wave[p.b]]
    if side:
        out.append(f"{len(side)} {'pair runs' if len(side) == 1 else 'pairs run'} side by side. Expected to touch the same file anyway: about {sum(p.risk for p in side):.1f}.")
    return out


def show(plan: Plan, every: bool = False) -> str:
    out = [f"{_count(len(plan.tasks), 'task')}, {_count(len(plan.waves), 'wave')}, {_count(plan.agents, 'agent')}", ""]
    for n, wave in enumerate(plan.waves, 1):
        out.append(f"Wave {n}")
        for i in wave:
            t = plan.task(i)
            out.append(f"  {t.name}" + (f" ({_num(t.minutes)} min)" if t.minutes else ""))
            chance = {g.path: g.p for g in plan.guesses[i]}
            likely = [f"{f} {chance[f]:.0%}" for f in plan.owns[i]]
            more = f" and {len(likely) - 4} more" if len(likely) > 4 else ""
            best = next((g for g in plan.guesses[i] if g.path not in plan.shared), None)
            unsure = f"unsure, best guess {best.path} {best.p:.0%}. " if best and best.p >= 0.05 else "no file could be predicted. "
            out.append("      " + (", ".join(likely[:4]) + more or unsure + "List files for a better estimate"))
    if plan.absent:
        out += ["", "Listed, but not in the last commit"]
        out += [f"  {plan.task(i).name}: {f} ({missing(f)})" for i, f in plan.absent]
    first = before(plan.tasks)
    ordered = {frozenset((i, j)) for i in first for j in first[i]}  # "after" separates these already
    shown = sorted((p for p in plan.pairs if every or p.apart and frozenset((p.a, p.b)) not in ordered), key=lambda p: -p.risk)
    out += ["", "Kept apart" if not every else "All pairs"]
    for p in shown:
        out.append(f"  {p.risk:4.0%}  {plan.task(p.a).name} / {plan.task(p.b).name}")
        out += [f"        {w}" for w in p.why]
    if not shown:
        out.append("  none")
    links = [(p, x) for p in plan.pairs if plan.wave(p.a) == plan.wave(p.b) for x in p.links]
    if links:
        out += ["", "Side by side, but one uses the other's code"]
        out += [f"  {plan.task(who).name}: {f} imports {g}, which {plan.task(p.b if who == p.a else p.a).name} may change" for p, (who, f, g) in links]
    if plan.shared:
        out += ["", "Leave these to whoever merges: " + ", ".join(plan.shared)]
    out += ["", *summary(plan)]
    if plan.commits < 50:
        out.append(f"There is little history to learn from (usable commits: {plan.commits}), so these estimates are weak.")
    return "\n".join(clean(s) for s in "\n".join(out).split("\n"))


def brief(plan: Plan, id: str) -> str:
    t, wave = plan.task(id), plan.waves[plan.wave(id)]
    out = [f"# {t.name}", ""]
    if t.description:
        out += [t.description, ""]
    out += [f"Wave {plan.wave(id) + 1} of {len(plan.waves)}. Work on your own branch named {id}, and commit there. Do not merge.", ""]
    mine = area(plan, id)
    out += ["## Your files", ""]
    out += [f"- {f}" for f in mine] or ["None could be predicted. Find them yourself, and stay out of the files below."]
    out += ["", "This is an estimate. You may change or add other files if the task needs it, except the ones below.", "", "## Do not touch", ""]
    theirs = [f"- {f} ({plan.task(i).name} is working on it)" for i in wave if i != id for f in area(plan, i) if f not in mine]
    kinds = [f"- {f} (left to whoever merges; put the line you would add in your final message)" for f in plan.shared]
    out += theirs + kinds or ["Nothing in particular."]
    if theirs or kinds:
        out += ["", "If you cannot finish without one of these, stop and say which one and why."]
    links = [(p, x) for p in plan.pairs if id in (p.a, p.b) and plan.wave(p.a) == plan.wave(p.b) for x in p.links]
    if links:
        out += ["", "## Shared code", ""]
        for p, (who, f, g) in links:
            other = plan.task(p.b if p.a == id else p.a).name
            if who == id:
                out.append(f"- {f} imports {g}, which {other} may change now. Rely only on what it does today.")
            else:
                out.append(f"- {f} imports your {g}, and {other} is working there now. Keep names, arguments and results as they are, or say in your final message what changed.")
    return "\n".join(clean(s) for s in "\n".join(out).split("\n")) + "\n"


def as_dict(plan: Plan) -> dict:
    return {
        "nanugi": 1,
        "commit": plan.rev,
        "agents": plan.agents,
        "threshold": plan.threshold,
        "waves": plan.waves,
        "shared": plan.shared,
        "absent": [{"task": i, "file": f} for i, f in plan.absent],
        "tasks": [
            {"id": t.id, "name": t.name, "files": t.files, "owns": plan.owns[t.id], "estimate": [{"path": g.path, "chance": round(g.p, 3), "why": g.why} for g in plan.guesses[t.id] if g.p >= 0.1]}
            for t in plan.tasks
        ],
        "pairs": [{"a": p.a, "b": p.b, "risk": round(p.risk, 3), "apart": p.apart, "why": p.why, "imports": [{"task": w, "file": f, "uses": g} for w, f, g in p.links]} for p in plan.pairs],
        "summary": summary(plan),
    }


def write(plan: Plan, folder: Path) -> list[Path]:
    """Never writes over a file. The plan comes first, so of two runs at once only one goes on."""
    texts = {folder / "plan.json": json.dumps(as_dict(plan), indent=2, ensure_ascii=False) + "\n"}
    texts |= {folder / f"wave{n}-{i}.md": brief(plan, i) for n, wave in enumerate(plan.waves, 1) for i in wave}
    folder.mkdir(parents=True, exist_ok=True)
    there = next((f for f in texts if f.exists()), None)
    for f, text in texts.items() if not there else ():
        try:
            with f.open("x", encoding="utf-8") as out:
                out.write(text)
        except FileExistsError:
            there = f
            break
    if there:
        raise NanugiError(f"{there} exists already and is left as it is. Choose another folder.")
    return list(texts)


def read(path: Path) -> dict:
    if path.is_dir():
        path = path / "plan.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise NanugiError(f"There is no plan at {path}. Make one with: nanugi plan TASKS -o FOLDER") from None
    except ValueError:
        raise NanugiError(f"{path} is not a nanugi plan.") from None
    if not isinstance(data, dict) or data.get("nanugi") != 1:
        raise NanugiError(f"{path} is not a nanugi plan.")
    try:
        ids = {t["id"] for t in data["tasks"] if isinstance(t["name"], str) and isinstance(t["files"], list) and isinstance(t["owns"], list)}
        whole = ids == {i for w in data["waves"] for i in w} and len(ids) == len(data["tasks"]) and isinstance(data["shared"], list)
    except (KeyError, TypeError):
        whole = False
    if not whole:
        raise NanugiError(f"{path} is damaged. Make the plan again.")
    return data
