from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, backtest, check, plan
from .git import NanugiError, Repo
from .predict import Index
from .tasks import load


def _share(text: str) -> float:
    try:
        v = float(text.rstrip("%")) / (100 if text.endswith("%") else 1)
    except ValueError:
        v = -1
    if not 0 < v <= 1:
        raise argparse.ArgumentTypeError("give a number above 0 and up to 1, such as 0.2 or 20%")
    return v


def _count(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError("give a whole number, 1 or more")
    return int(text)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="nanugi", description="Estimate which tasks are likely to touch the same files before agents start.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def cmd(name, text):
        p = sub.add_parser(name, help=text, description=text)
        p.add_argument("--repo", default=".", help="the git repository (default: this folder)")
        return p

    p = cmd("plan", "propose waves for a task list")
    p.add_argument("tasks", type=Path, help="task list, .toml or .md")
    p.add_argument("-o", "--out", type=Path, metavar="FOLDER", help="write plan.json and a brief for each agent here")
    p.add_argument("--agents", type=_count, help="never use more than this many at once")
    p.add_argument("--risk", type=_share, default=plan.APART, help="keep pairs apart from this risk on (default: 20%%)")
    p.add_argument("--all", action="store_true", help="show every pair, not only the ones kept apart")
    p.add_argument("--json", action="store_true", help="print the plan as JSON")
    p = cmd("files", "show which files each task is expected to touch, and why")
    p.add_argument("tasks", type=Path)
    p.add_argument("-n", type=_count, default=10, help="files to show for each task (default: 10)")
    p = cmd("check", "compare the finished branches with the plan and try the merges")
    p.add_argument("plan", type=Path, help="the folder given to plan -o")
    p.add_argument("--base", default="HEAD", help="the branch the work will be merged into (default: HEAD)")
    p.add_argument("--branch", action="append", default=[], metavar="TASK=BRANCH", help="which branch belongs to a task, if the names differ")
    p = cmd("backtest", "measure the predictions on this repository's own history")
    p.add_argument("--groups", type=_count, default=12, help="how many groups of 8 changes to replay (default: 12)")
    a = ap.parse_args(argv)
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    try:
        return run(a)
    except (NanugiError, OSError) as e:
        print("Error: " + "\n".join(plan.clean(s) for s in str(e).split("\n")), file=sys.stderr)
        return 1


def run(a) -> int:
    repo = Repo(a.repo)
    if a.cmd == "plan":
        got = plan.make(load(a.tasks), Index(repo), a.agents, a.risk)
        files = plan.write(got, a.out) if a.out else []
        print(json.dumps(plan.as_dict(got), indent=2, ensure_ascii=False) if a.json else plan.show(got, a.all))
        if a.out:
            print(f"\nWrote plan.json and {len(files) - 1} briefs to {a.out}.", file=sys.stderr if a.json else sys.stdout)
    elif a.cmd == "files":
        tasks, index = load(a.tasks), Index(repo)
        for t in tasks:
            print(plan.clean(t.name))
            for g in index.estimate(t)[: a.n]:
                print(plan.clean(f"  {g.p:4.0%}  {g.path}  ({g.why})"))
            for f in index.absent(t):
                if "*" in f or "?" in f:  # a plain name is in the estimate above
                    print(plan.clean(f"        {f}  (listed in the task, {plan.missing(f)})"))
    elif a.cmd == "check":
        given = {}
        for item in a.branch:
            task, eq, ref = item.partition("=")
            if not eq or not ref:
                raise NanugiError(f"Write --branch TASK=BRANCH, not {item}.")
            given[task] = ref
        data = plan.read(a.plan)
        r = check.run(repo, data, a.base, given)
        print(check.show(r, data, a.base))
        return 2 if r.bad else 0
    elif a.cmd == "backtest":
        for one in (False, True):
            pairs = backtest.run(repo, groups=a.groups, name_one=one)
            if not pairs:
                raise NanugiError("There is too little history on the main line for a backtest.")
            real = sum(p.truth for p in pairs)
            s, f = backtest.score(pairs, lambda p: p.risk >= plan.APART), backtest.score(pairs, lambda p: p.folder)
            print("With the title and one listed file" if one else "With the title only")
            print(f"  {real} of {len(pairs)} pairs of changes shared a file ({real / len(pairs):.0%})")
            print(f"  nanugi       kept apart {s['kept_apart']}, {s['precision']:.0%} of them rightly, and caught {s['recall']:.0%} of the overlaps")
            print(f"  same folder  kept apart {f['kept_apart']}, {f['precision']:.0%} of them rightly, and caught {f['recall']:.0%} of the overlaps")
            for name, n, said, was in backtest.bins(pairs):
                print(f"    predicted {name}: {n} pairs, {said:.0%} on average, {was:.0%} shared a file")
    return 0
