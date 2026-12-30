"""Fit the weights in src/nanugi/model.py and measure them on repositories that were not used.

Usage: python tools/fit.py FOLDER, where FOLDER holds clones of the repositories below.
Their code is parsed but never run.
"""
import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nanugi import backtest as bt  # noqa: E402
from nanugi import model  # noqa: E402
from nanugi.git import Repo  # noqa: E402

TRAIN = ["click", "flask", "express", "httpx"]
TRIED = ["pytest", "requests", "fastify", "core"]  # looked at once before the wording term was added
TEST = ["black", "axios", "eslint", "sphinx"]  # never used for fitting; see README on how often they were measured
KEYS = [k for k in model.FILE if k != "bias"]


def logistic(rows, ys, rounds=400, ridge=1e-3):
    """Newton's method on a small dense problem."""
    n = len(rows[0])
    w = [0.0] * n
    for _ in range(min(rounds, 25)):
        grad, hess = [ridge * v for v in w], [[ridge * (i == j) for j in range(n)] for i in range(n)]
        for x, y in zip(rows, ys, strict=True):
            on = [i for i in range(n) if x[i]]
            p = 1 / (1 + math.exp(-max(-30, min(30, sum(w[i] * x[i] for i in on)))))
            for i in on:
                grad[i] += (p - y) * x[i]
                for j in on:
                    hess[i][j] += p * (1 - p) * x[i] * x[j]
        a = [hess[i] + [grad[i]] for i in range(n)]
        for i in range(n):
            k = max(range(i, n), key=lambda r: abs(a[r][i]))
            a[i], a[k] = a[k], a[i]
            for r in range(n):
                if r != i:
                    f = a[r][i] / a[i][i]
                    a[r] = [u - f * v for u, v in zip(a[r], a[i], strict=True)]
        step = [a[i][n] / a[i][i] for i in range(n)]
        w = [u - v for u, v in zip(w, step, strict=True)]
        if max(map(abs, step)) < 1e-6:
            break
    return w


def collect(folder, names, name_one, on_task=None):
    out = []
    for name in names:
        t = time.time()
        got = bt.run(Repo(folder / name), name_one=name_one, on_task=on_task)
        for p in got:
            p.group = (name, p.group)
        out += got
        print(f"  {name}: {len(got)} pairs, {sum(p.truth for p in got)} overlap, {time.time() - t:.0f} s", file=sys.stderr)
    return out


def fit(folder):
    rows, ys = [], []

    def on_task(guesses, files):
        for g in guesses:
            if "listed" not in g.x:
                rows.append([1.0] + [g.x.get(k, 0.0) for k in KEYS])
                ys.append(g.path in files)

    for name_one in (False, True):
        collect(folder, TRAIN, name_one, on_task)
    w = logistic(rows, ys)
    model.FILE.update({"bias": w[0]} | dict(zip(KEYS, w[1:], strict=True)))
    model.FILE["listed"] = 7.0  # set by hand: a listed file is taken at its word
    for kind, one in (("text", False), ("listed", True)):
        pairs = collect(folder, TRAIN, one)
        raw = [min(max(p.raw, 1e-6), 1 - 1e-6) for p in pairs]
        model.PAIR[kind] = tuple(logistic([[math.log(r / (1 - r)), p.wording, 1.0] for r, p in zip(raw, pairs, strict=True)], [p.truth for p in pairs]))
    body = ", ".join(f'"{k}": {v:.3f}' for k, v in model.FILE.items())
    pair = ", ".join(f'"{k}": ({a:.3f}, {b:.3f}, {c:.3f})' for k, (a, b, c) in model.PAIR.items())
    head = '"""Weights fitted by tools/fit.py on four public repositories. Do not edit by hand."""\n\n'
    Path(model.__file__).write_text(head + f"FILE = {{{body}}}\nPAIR = {{{pair}}}\n", encoding="utf-8")


def report(pairs):
    real = sum(p.truth for p in pairs)
    rate = real / len(pairs)
    print(f"{len(pairs)} pairs, {real} overlap ({rate:.1%})")
    rules = [
        ("nanugi, risk 20%", lambda p: p.risk >= 0.2),
        ("nanugi, risk 30%", lambda p: p.risk >= 0.3),
        ("nanugi, risk 50%", lambda p: p.risk >= 0.5),
        ("same folder", lambda p: p.folder),
        ("same file", lambda p: p.same_file),
        ("shared word in title", lambda p: p.title > 0),
        ("everything apart", lambda p: True),
    ]
    for name, rule in rules:
        s = bt.score(pairs, rule)
        lo, hi = bt.spread(pairs, lambda q, r=rule: bt.score(q, r)["precision"])
        lo2, hi2 = bt.spread(pairs, lambda q, r=rule: bt.score(q, r)["recall"])
        print(f"  {name:22} apart {s['kept_apart']:5}  precision {s['precision']:.2f} ({lo:.2f} to {hi:.2f})  recall {s['recall']:.2f} ({lo2:.2f} to {hi2:.2f})")
    for name, value in [("nanugi", lambda p: p.risk), ("same folder", lambda p: p.folder), ("same file", lambda p: p.same_file), ("title words", lambda p: p.title)]:
        lo, hi = bt.spread(pairs, lambda q, v=value: bt.auc(q, v), 200)
        print(f"  AUC {name:12} {bt.auc(pairs, value):.3f} ({lo:.3f} to {hi:.3f})")
    print(f"  Brier {bt.brier(pairs):.3f}, always saying the average {bt.brier(pairs, rate):.3f}")
    for row in bt.bins(pairs):
        print(f"    predicted {row[0]:12} n {row[1]:5} mean {row[2]:.0%} overlapped {row[3]:.0%}")


def merges(folder, pairs):
    """Pairs of merged branches: does git find a conflict?"""
    rows = []
    for p in pairs:
        if p.tips:
            repo = Repo(folder / p.group[0])
            a, b = p.tips
            inside = any(repo.run("merge-base", "--is-ancestor", x, y, ok=(0, 1)).returncode == 0 for x, y in ((a, b), (b, a)))
            if not inside and repo.run("merge-base", a, b, ok=(0, 1)).returncode == 0:
                rows.append((p.risk, bool(repo.conflicts(*p.tips)), p.truth))
    print(f"  {len(rows)} branch pairs, {sum(r[1] for r in rows)} conflict, of these {sum(r[1] and r[2] for r in rows)} share a file outside changelogs")
    for name, part in (("risk 20% or more", [r for r in rows if r[0] >= 0.2]), ("risk below 20%", [r for r in rows if r[0] < 0.2])):
        print(f"    {name}: {sum(r[1] for r in part)} of {len(part)} conflict")


if __name__ == "__main__":
    where = Path(sys.argv[1])
    if "--fit" in sys.argv:
        fit(where)
    for one in (False, True):
        print("Title and one listed file" if one else "Title only")
        for label, names in (("train", TRAIN), ("tried", TRIED), ("test", TEST)):
            print(label, ", ".join(names))
            got = collect(where, names, one)
            report(got)
            if label != "train":
                merges(where, got)
                for n in names:
                    part = [p for p in got if p.group[0] == n]
                    s = bt.score(part, lambda p: p.risk >= 0.2)
                    print(f"  {n}: rate {sum(p.truth for p in part) / len(part):.0%}, precision {s['precision']:.2f}, recall {s['recall']:.2f}, AUC {bt.auc(part, lambda p: p.risk):.2f}")
