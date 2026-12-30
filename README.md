# nanugi

Estimate which tasks are likely to touch the same files before you give them to several agents.

Git worktrees keep agents out of each other's folders, but the branches still have to fit together. In a set of 107,000 pull requests by coding agents, 27.67% had merge conflicts ([arXiv 2604.03551](https://arxiv.org/abs/2604.03551)). When pairs of agent pull requests that were open at the same time were merged for real, 19.8% conflicted if both came from the same agent and 41.7% if they came from different ones ([arXiv 2607.04697](https://arxiv.org/abs/2607.04697)).

nanugi (나누기, Korean for "dividing") reads your task list and the repository, estimates which files each task will touch, and proposes waves that keep risky pairs apart. It lowers the chance of a conflict and does not rule one out. This is part of its answer for [six invented tasks](https://github.com/hyeonjoong/nanugi/blob/main/examples/tasks.toml) on Flask:

```text
6 tasks, 4 waves, 2 agents

Wave 3
  Custom JSON provider docs (20 min)
      docs/api.rst 100%, src/flask/json/__init__.py 48%
  Partitioned session cookie (30 min)
      src/flask/sessions.py 100%, tests/test_basic.py 58%, src/flask/app.py 46%

Kept apart
  100%  Partitioned session cookie / Session cookie name per blueprint
        src/flask/sessions.py: Partitioned session cookie, listed in the task. Session cookie name per blueprint, listed in the task
   24%  Stream large JSON responses / Session cookie name per blueprint
        src/flask/json/__init__.py and src/flask/app.py changed together in 8 of the 21 commits that changed src/flask/json/__init__.py

Leave these to whoever merges: CHANGES.rst

Time: 125 minutes in waves, 155 one after another. At best 19% less.
This leaves out merging, review and rework.
2 pairs run side by side. Expected to touch the same file anyway: about 0.3.
```

[한국어 안내](https://github.com/hyeonjoong/nanugi/blob/main/README.ko.md) | [Design notes (Korean)](https://github.com/hyeonjoong/nanugi/blob/main/docs/planning.ko.md)

## Start

```bash
pip install git+https://github.com/hyeonjoong/nanugi
```

Write the tasks in `tasks.toml`. Only the name is required.

```toml
[[task]]
name = "Partitioned session cookie"
description = "Let `SecureCookieSessionInterface` set the Partitioned attribute from a new config key."
files = ["src/flask/sessions.py"]
minutes = 30

[[task]]
name = "Document it"
files = ["docs/config.rst"]
after = ["Partitioned session cookie"]
```

`files` takes paths from the top of the repository, folders, and patterns with `*`, `**` and `?`. The plan names every entry that matches nothing in the last commit.

Markdown works too, with a `##` heading or a list item for each task ([example](https://github.com/hyeonjoong/nanugi/blob/main/examples/tasks.md)). Then, in the repository:

```bash
nanugi plan tasks.toml -o plan
```

This prints the plan and writes `plan/plan.json` and a brief for each agent: the files it may expect to change, the files other agents in the same wave are working on, and the files left to whoever merges. It never writes over a file, so use a new folder for each plan. Give each agent its brief and a branch with the name in the brief. When a wave is finished:

```bash
nanugi check plan --base main
```

```text
Left their area
  Receipt changed shop/cart.py, which belongs to Discount

Merges that conflict
  Discount with Receipt: shop/cart.py
```

`check` exits with 2 if someone left their area or a merge conflicts. The trial merges use `git merge-tree` and a temporary object store, so no branch, worktree, index or object in your repository changes. Hooks, filters and merge drivers from the repository's own config are not run. Git's normal text merge takes the place of such a driver.

## How it works

For every task, each file gets a chance of being touched, from:

- files the task lists, and files or symbols its text names
- file names that match the wording
- past commits with similar wording, and what they changed
- files that changed together with the likely ones
- tests of the likely files, and files that import them (Python is read with `ast`, JavaScript and TypeScript by a small scanner)
- files that change all the time

`nanugi files tasks.toml` shows these with the reason. The weights were fitted on the history of four public repositories, not set by hand, except for listed files, which are taken at their word.

Two tasks are kept apart if the risk that they touch the same file is 20% or more (`--risk` changes this), if they list the same file or one lists a folder that holds the other's file, or if both seem to add a database migration. Lock files and changelogs do not count: agents are told to leave them alone, and you add the lines when merging. If one task uses code that another is changing, the plan and both briefs say so, but the two are not kept apart.

The waves are filled by a simple rule: tasks with the longest chain behind them go first. A shorter plan can exist. In 1,500 random lists of up to six tasks, 89% of the plans were as short as possible and the worst took 1.7 times as long. If fewer agents finish as early, it proposes fewer.

## What was tested

Real history was replayed. Eight consecutive changes were treated as a list of tasks, with only their titles as descriptions. nanugi saw the repository as it was before the first of them. A pair counts as an overlap if both changes touched the same file, lock files and changelogs aside. The weights come from click, flask, express and httpx. The numbers below come from black, axios, eslint and sphinx, which were not used for fitting: 1,344 pairs, 267 of them overlaps (20%). Intervals (95%) resample whole groups.

Title only:

| rule | pairs kept apart | precision | recall |
|---|---|---|---|
| nanugi, 20% (default) | 479 | 0.40 (0.27 to 0.52) | 0.71 (0.58 to 0.82) |
| nanugi, 30% | 209 | 0.58 (0.42 to 0.72) | 0.46 (0.27 to 0.62) |
| titles share a word | 314 | 0.43 (0.27 to 0.57) | 0.51 (0.34 to 0.65) |
| named files in the same folder | 51 | 0.73 (0.23 to 0.91) | 0.14 (0.02 to 0.33) |

Title and one listed file, which was always a file that the change really touched:

| rule | pairs kept apart | precision | recall |
|---|---|---|---|
| nanugi, 20% (default) | 387 | 0.54 (0.41 to 0.67) | 0.79 (0.65 to 0.89) |
| nanugi, 50% | 238 | 0.81 (0.71 to 0.89) | 0.72 (0.56 to 0.86) |
| listed files in the same folder | 370 | 0.52 (0.40 to 0.65) | 0.73 (0.56 to 0.88) |
| the same listed file | 172 | 1.00 | 0.64 (0.47 to 0.81) |

What this says:

- Listing one file for each task helps more than anything nanugi does with the text. Comparing those lists by eye already finds 64% of the overlaps.
- With titles only, 6 of 10 pairs kept apart by default did not need it, and 3 of 10 overlaps were missed. That is better than comparing words in titles, but not by much.
- At the default setting with listed files, nanugi is about as good as "same folder". Its advantage shows at 50%: a similar share of overlaps found, with far fewer false alarms. This did not hold everywhere: on the four repositories used for fitting, 50% found 48% of the overlaps and "same folder" 66%.

Calibration, with one listed file:

| predicted | pairs | mean prediction | shared a file |
|---|---|---|---|
| 0 to 10% | 621 | 6% | 4% |
| 10 to 20% | 336 | 14% | 10% |
| 20 to 35% | 107 | 26% | 7% |
| 35 to 50% | 42 | 43% | 21% |
| 50 to 70% | 21 | 59% | 38% |
| 70 to 100% | 217 | 93% | 85% |

The order is right at both ends, but risks between 20% and 70% were too high here. With titles only they were closer (25% predicted, 27% real in the 20 to 35% range).

Four other repositories (pytest, requests, fastify, vue core) were looked at while the method was still changing. The four in the tables were measured more than once: a correction for short histories came after the first time and moved no precision or recall in the tables by more than 0.02, and later fixes moved one pair.

`nanugi backtest` runs the same test on your own repository.

Real conflicts could not be tested this way. In the eight repositories not used for fitting, only 42 of the replayed pairs were merged branches that had been open at the same time, and none conflicted.

A small trial used Claude Haiku agents on an invented project with three tasks, two of which change the same function. All at once, one of the merges conflicted in both of 2 rounds. In the two waves nanugi proposed, none did in 2 rounds. The tasks were chosen so that a conflict was likely, so this shows that the steps work together, not how often they help.

## Limits

- Sharing a file is not the same as a conflict. Git merges many shared files without trouble, so nanugi is on the careful side.
- Separate files can still break each other. nanugi points out imports between tasks, but only tests on the merged code can tell.
- With a short history (it warns below 50 commits) and no listed files, it knows little.
- Matching by wording works for English. In other languages it relies on file names, symbols and listed files.
- Real tasks are described before the work, and commit titles after it. Results on your lists may be worse.
- Imports and symbols are read for Python, JavaScript and TypeScript only. Other files are still covered by history and names.
- In a partial clone, files that were not downloaded are not read, because nanugi never goes to the network.
- Uncommitted changes are ignored when planning. `check` counts them, but cannot try to merge them.

## Similar tools

[Clash](https://github.com/clash-sh/clash) and [git-parsec](https://docs.rs/crate/git-parsec/0.1.1/source/src/conflict/detector.rs) compare worktrees once agents have started to edit. [Nerveplane](https://arxiv.org/abs/2610.07261) plans before the work, from the scope that each work item declares. nanugi estimates the scope when nobody has declared it, and reports how often that estimate is right.

## Development

```bash
pip install -e ".[test]"
```

```bash
pytest -n auto
```

`python tools/fit.py FOLDER --fit` repeats the fitting and the tables from clones of the twelve repositories. Without `--fit` it only measures. The code in the clones is parsed and never run.

No dependencies besides Python 3.11 and git (2.38 or newer for `check`). MIT license.
