"""After the agents: who left their area, and which merges conflict. No branch is changed."""
from __future__ import annotations

from dataclasses import dataclass, field

from .git import NanugiError, Repo
from .plan import clean
from .predict import covers, shared_kind


@dataclass
class Report:
    branches: dict[str, str]
    missing: list[str]
    changed: dict[str, list[str]]
    loose: dict[str, list[str]]  # not committed yet
    trespass: list[tuple[str, str, str]] = field(default_factory=list)  # (task, file, whose it is)
    unplanned: dict[str, list[str]] = field(default_factory=dict)
    conflicts: list[tuple[str, str, list[str]]] = field(default_factory=list)

    @property
    def bad(self) -> bool:
        return bool(self.trespass or self.conflicts)


def find_branches(repo: Repo, ids: list[str], given: dict[str, str]) -> dict[str, str]:
    refs = [r.removeprefix("refs/heads/") for r in repo.text("for-each-ref", "--format=%(refname)", "refs/heads").split()]
    out = {}
    for i in ids:
        if i in given:
            repo.commit(given[i])
            out[i] = given[i]
            continue
        hits = [r for r in refs if r == i or r.endswith("/" + i) or r == "worktree-" + i]
        if len(hits) > 1:
            raise NanugiError(f"Several branches fit {i}: {', '.join(hits)}. Choose one with --branch {i}=NAME.")
        if hits:
            out[i] = hits[0]
    return out


def run(repo: Repo, plan: dict, base: str = "HEAD", given: dict[str, str] | None = None) -> Report:
    given = given or {}
    tasks = {t["id"]: t for t in plan["tasks"]}
    for i in given:
        if i not in tasks:
            raise NanugiError(f"The plan has no task {i}. It has: {', '.join(tasks)}.")
    top = repo.commit(base)
    branches = find_branches(repo, list(tasks), given)
    if not branches:
        raise NanugiError("No branch matches a task. Name them with --branch TASK=BRANCH. The tasks are: " + ", ".join(tasks) + ".")
    # From here on only commit ids are passed to git. A branch name could look like an option or be a tag as well.
    tips = {i: repo.commit(ref if i in given else "refs/heads/" + ref) for i, ref in branches.items()}
    trees = repo.worktrees()
    r = Report(branches, [i for i in tasks if i not in branches], {}, {})
    for i, ref in branches.items():
        r.changed[i] = repo.changed(top, tips[i])
        r.loose[i] = []
        if ref in trees:
            rows = Repo(trees[ref]).text("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--ignore-submodules=dirty").split("\0")
            r.loose[i] = [row[3:] for row in rows if row]
    wave = {i: n for n, w in enumerate(plan["waves"]) for i in w}
    everything = {i: sorted({*r.changed[i], *r.loose[i]}) for i in branches}

    def owns(i, f):
        t = tasks[i]
        return f in t["owns"] or any(covers(p, f) for p in t["files"])

    for i, files in everything.items():
        for f in files:
            if owns(i, f):
                continue
            whose = [j for j in tasks if j != i and wave[j] == wave[i] and owns(j, f)]
            if whose:
                r.trespass.append((i, f, tasks[whose[0]]["name"]))
            elif f in plan["shared"] or shared_kind(f):
                r.trespass.append((i, f, "whoever merges"))
            else:
                r.unplanned.setdefault(i, []).append(f)
    ids = [i for i in branches if r.changed[i]]
    for n, i in enumerate(ids):
        for j, ref in [(None, top), *((j, tips[j]) for j in ids[n + 1 :])]:
            files = repo.conflicts(tips[i], ref)
            if files:
                r.conflicts.append((i, j or base, files))
    return r


def show(r: Report, plan: dict, base: str) -> str:
    name = {t["id"]: t["name"] for t in plan["tasks"]}
    out = [f"Compared with {base}"]
    for i, ref in r.branches.items():
        n = len(r.changed[i])
        out.append(f"  {name[i]} ({ref}): {n} {'file' if n == 1 else 'files'} changed" + (f", {len(r.loose[i])} not committed" if r.loose[i] else ""))
    if r.missing:
        out.append("  no branch yet: " + ", ".join(name[i] for i in r.missing))
    out += ["", "Left their area"]
    out += [f"  {name[i]} changed {f}, which belongs to {who}" for i, f, who in r.trespass] or ["  nobody"]
    if r.unplanned:
        out += ["", "Not in the plan"]
        out += [f"  {name[i]}: {', '.join(fs[:8])}" + (f" and {len(fs) - 8} more" if len(fs) > 8 else "") for i, fs in r.unplanned.items()]
    out += ["", "Merges that conflict"]
    out += [f"  {name[i]} with {name.get(j, j)}: {', '.join(fs)}" for i, j, fs in r.conflicts] or ["  none"]
    if any(r.loose.values()):
        out += ["", "Work that is not committed was not part of the trial merges."]
    out += ["", "A merge without conflicts can still break the code. Run the tests on the merged result."]
    return "\n".join(clean(s) for s in out)
