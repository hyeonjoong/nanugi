import pytest

from nanugi import backtest, model
from nanugi.git import Repo
from nanugi.predict import Guess, Index, overlap, shared_kind, test_stem, words
from nanugi.tasks import Task

test_stem.__test__ = False


def guess(path, p, **x):
    return Guess(path, p, "", x)


def test_overlap_by_hand(monkeypatch):
    monkeypatch.setattr(model, "PAIR", {"text": (1.0, 0.0, 0.0), "listed": (1.0, 0.0, 0.0)})
    a = [guess("x", 0.5), guess("y", 0.4), guess("only-a", 1.0)]
    b = [guess("x", 0.4), guess("y", 0.5), guess("only-b", 1.0)]
    risk, both = overlap(a, b)
    assert risk == pytest.approx(1 - 0.8 * 0.8)
    assert [t[1].path for t in both] == ["x", "y"]
    assert overlap(a, b, skip={"x"})[0] == pytest.approx(0.2)


def test_listed_pairs_use_their_own_scale(monkeypatch):
    monkeypatch.setattr(model, "PAIR", {"text": (0.0, 0.0, 0.0), "listed": (1.0, 0.0, 0.0)})
    a, b = [guess("x", 0.3, listed=1)], [guess("x", 0.5, listed=1)]
    assert overlap(a, b)[0] == pytest.approx(0.15)
    assert overlap(a, [guess("x", 0.5)])[0] == pytest.approx(0.5)


def test_history_counts(shop):
    index = Index(Repo(shop.path))
    assert index.together("shop/cart.py", "shop/price.py") == (3, 4)
    assert index.together("shop/price.py", "shop/cart.py") == (3, 3)
    assert index.often["shop/cart.py"] == pytest.approx(4 / 24)
    assert index.together("shop/cart.py", "nothing.py") == (0, 4)


def test_reasons(shop):
    index = Index(Repo(shop.path))
    by = {g.path: g for g in index.estimate(Task("Receipts", "`send_receipt` should add a line, see docs/guide.md"))}
    assert by["shop/mail.py"].why == "defines send_receipt"
    assert by["docs/guide.md"].why == "named in the task"
    by = {g.path: g for g in index.estimate(Task("Anything", files=["shop/cart.py", "shop/new.py"]))}
    assert by["shop/cart.py"].p >= 0.95 and by["shop/cart.py"].why == "listed in the task"
    assert by["shop/new.py"].why == "listed in the task, does not exist yet"
    assert by["shop/price.py"].x["together"] == pytest.approx(3 / 6)
    assert by["tests/test_cart.py"].x["test"] == 1 and by["tests/test_cart.py"].x["import"] == 1


def test_korean_particles(shop):
    index = Index(Repo(shop.path))
    for text, why in (("cart.py를 고친다", "named in the task"), ("shop/cart.py에서 오류", "named in the task"), ("add_item을 고친다", "defines add_item")):
        assert {g.path: g.why for g in index.estimate(Task(text))}["shop/cart.py"] == why


def test_patterns(shop):
    index = Index(Repo(shop.path))
    assert index.match("shop") == index.match("shop/**") == ["shop/__init__.py", "shop/cart.py", "shop/mail.py", "shop/price.py"]
    assert index.match("**/test_*.py") == ["tests/test_cart.py"]
    assert index.match("*.md") == ["CHANGELOG.md"]
    assert index.match("shop/[x") == []


def test_later_commits_are_not_seen(shop):
    before = shop.git("rev-parse", "HEAD")
    shop.save("Secret future", {"shop/future.py": "def future_name(): pass\n"})
    index = Index(Repo(shop.path), before)
    assert "shop/future.py" not in index.files and "future_name" not in index.graph.defs
    assert index.count["shop/future.py"] == 0 and len(index.commits) == 4


def test_one_commit_proves_little(project):
    project.save("Start", {"a.py": "", "b.py": ""})
    project.save("Colour the button", {"a.py": "1"})
    guess = {g.path: g.p for g in Index(Repo(project.path)).estimate(Task("Colour the button"))}
    assert guess["a.py"] < 0.2 and "b.py" not in guess


def test_small_helpers():
    assert words("Fixed the streamingResponses in JSONProvider") == ["stream", "respons", "json", "provider"]
    assert [test_stem(p) for p in ("tests/test_a.py", "a_test.go", "src/b.spec.ts", "src/b.ts", "test/res.json.js")] == ["a", "a", "b", None, "res"]
    assert [shared_kind(p) for p in ("web/yarn.lock", "CHANGES.rst", "docs/changelog.md", "changes.py", "src/history.ts")] == ["lock file", "changelog", "changelog", None, None]


def pair(risk, truth, group=0):
    return backtest.Pair(risk, truth, False, False, 0, 0, 0, group)


def test_scores_by_hand():
    pairs = [pair(0.9, True), pair(0.6, False), pair(0.3, True), pair(0.1, False), pair(0.05, True)]
    got = backtest.score(pairs, lambda p: p.risk >= 0.3)
    assert got == {"kept_apart": 3, "precision": 2 / 3, "recall": 2 / 3}
    assert backtest.brier(pairs) == pytest.approx((0.01 + 0.36 + 0.49 + 0.01 + 0.9025) / 5)
    assert backtest.auc(pairs, lambda p: p.risk) == pytest.approx(3 / 6)
    assert backtest.bins(pairs)[0] == ("0% to 10%", 1, 0.05, 1.0)
    assert backtest.score([], lambda p: True) == {"kept_apart": 0, "precision": 0.0, "recall": 0.0}


def test_backtest_reads_the_main_line(project):
    project.save("Start", {"a.py": "", "b.py": "", "CHANGELOG.md": ""})
    project.git("checkout", "-q", "-b", "side")
    tip = project.save("wip", {"a.py": "1"})
    project.git("checkout", "-q", "main")
    project.git("merge", "-q", "--no-ff", "side", "-m", "Merge pull request #7 from x/side\n\nSpeed up a")
    project.save("Bump b from 1 to 2", {"b.py": "2"})
    project.save("Tidy b (#8)", {"b.py": "3"})
    rows = backtest.history(Repo(project.path), "HEAD", 100)
    assert [(r[2], r[3], r[4]) for r in rows] == [("Speed up a", ["a.py"], tip), ("Tidy b", ["b.py"], None)]


def test_backtest_truth(project):
    project.save("Start", {"a.py": "", "b.py": "", "CHANGELOG.md": ""})
    for n in range(12):
        project.save(f"Work {n}", {("a.py" if n % 2 else "b.py"): str(n), "CHANGELOG.md": str(n)})
    pairs = backtest.run(Repo(project.path), groups=1)
    # 8 tasks, 4 on each file: 2 * (4 * 3 / 2) of 28 pairs share a file. The changelog does not count.
    assert (len(pairs), sum(p.truth for p in pairs)) == (28, 12)
    assert backtest.score(backtest.run(Repo(project.path), groups=1, name_one=True), lambda p: p.same_file) == {"kept_apart": 12, "precision": 1.0, "recall": 1.0}
