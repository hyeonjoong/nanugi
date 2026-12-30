import json
import os
import re

import pytest
from conftest import Project

from nanugi import plan
from nanugi.cli import main
from nanugi.git import Repo
from nanugi.predict import Index
from nanugi.tasks import Task

F = frozenset
TASKS = [Task("A", minutes=30), Task("B", minutes=20), Task("C", after=["a"], minutes=10), Task("D", minutes=60)]


def test_waves_by_hand():
    waves = plan.schedule(TASKS, {F("ab")})
    assert waves == [["a", "d"], ["b", "c"]]
    assert plan.total(waves, plan.lengths(TASKS)) == 80
    assert plan.schedule(TASKS, {F("ab")}, 1) == [["d"], ["a"], ["b"], ["c"]]
    assert plan.schedule(TASKS, {F(p) for p in ("ab", "ad", "bd")}) == [["d"], ["a"], ["b", "c"]]
    assert plan.chain(TASKS) == ["d"]
    assert plan.chain([Task("A"), Task("B", after=["a"]), Task("C", after=["b"]), Task("D")]) == ["a", "b", "c"]
    assert plan.before([Task("A"), Task("B", after=["a"]), Task("C", after=["b"])]) == {"a": set(), "b": {"a"}, "c": {"a", "b"}}
    assert plan.lengths([Task("A", minutes=10), Task("B", minutes=40), Task("C")]) == {"a": 10, "b": 40, "c": 25}


LIST = """
[[task]]
name = "Discount"
files = ["shop/cart.py"]
minutes = 30
[[task]]
name = "Cart limit"
files = ["shop/cart.py"]
minutes = 20
[[task]]
name = "Receipt"
files = ["shop/mail.py", "shop/new.py"]
minutes = 40
[[task]]
name = "Guide"
files = ["docs/guide.md"]
after = ["Receipt"]
minutes = 10
"""


@pytest.fixture
def listed(shop, tmp_path_factory):
    f = tmp_path_factory.mktemp("list") / "tasks.toml"
    f.write_text(LIST, encoding="utf-8")
    return f


def test_plan_text(shop, listed, capsys):
    assert main(["plan", str(listed), "--repo", str(shop.path), "-o", str(listed.parent / "out")]) == 0
    out = capsys.readouterr().out
    assert out.startswith("4 tasks, 2 waves, 2 agents\n")
    assert "Discount / Cart limit\n        shop/cart.py: Discount, listed in the task. Cart limit, listed in the task" in out
    # wave 1 is Discount (30) and Receipt (40), wave 2 is Cart limit (20) and Guide (10): 60 of 100 minutes
    assert "Time: 60 minutes in waves, 100 one after another. At best 40% less." in out
    assert "Longest chain: Receipt, then Guide (50 minutes)." in out
    assert "2 pairs run side by side." in out
    assert "There is little history to learn from (usable commits: 4)" in out
    one = (listed.parent / "out" / "wave1-discount.md").read_text(encoding="utf-8")
    mine, theirs = one.split("## Do not touch")
    assert "- shop/cart.py" in mine and "- shop/mail.py (Receipt is working on it)" in theirs and "- shop/new.py (Receipt" in theirs


def test_expected_overlaps_add_up(shop, listed):
    from nanugi.tasks import load

    p = plan.make(load(listed), Index(Repo(shop.path)))
    risk = {F((x.a, x.b)): x.risk for x in p.pairs}
    side = risk[F(("discount", "receipt"))] + risk[F(("cart-limit", "guide"))]
    assert plan.summary(p)[-1].endswith(f"about {side:.1f}.")


def test_same_listed_file_is_always_apart(shop):
    p = plan.make([Task("One", files=["CHANGELOG.md"]), Task("Two", files=["CHANGELOG.md"])], Index(Repo(shop.path)), threshold=1.0)
    assert len(p.waves) == 2 and p.shared == []


def test_import_between_tasks_is_shown(shop):
    p = plan.make([Task("Caller", files=["shop/cart.py"]), Task("Callee", files=["shop/price.py"])], Index(Repo(shop.path)), threshold=1.0)
    assert p.pairs[0].links == [("caller", "shop/cart.py", "shop/price.py")]
    assert "shop/cart.py and shop/price.py changed together in 3 of the 4 commits that changed shop/cart.py" in p.pairs[0].why
    assert "Caller: shop/cart.py imports shop/price.py, which Callee may change" in plan.show(p)
    assert "shop/cart.py imports your shop/price.py, and Caller is working there now" in plan.brief(p, "callee")
    assert "Rely only on what it does today" in plan.brief(p, "caller")


def test_migrations_stay_apart(shop):
    shop.save("Schema", {"db/migrations/0001_init.py": ""})
    p = plan.make([Task("Email column", "Add a migration for users"), Task("Order index", "Needs a migration")], Index(Repo(shop.path)), threshold=1.0)
    assert len(p.waves) == 2 and p.pairs[0].why[0].startswith("both may add a database migration")


def test_file_names_cannot_send_control_codes():
    assert plan.clean("a\x1b[31mb\nc") == "a\\x1b[31mb\\x0ac"


def branch(project, name, files):
    project.git("checkout", "-q", "-b", name, "main")
    project.save(name, files)
    project.git("checkout", "-q", "main")


def test_check(shop, listed, capsys):
    out = listed.parent / "out"
    main(["plan", str(listed), "--repo", str(shop.path), "-o", str(out)])
    branch(shop, "discount", {"shop/cart.py": "discount\n", "extra.py": "", "CHANGELOG.md": "# Changes\n- d\n"})
    branch(shop, "agent/receipt", {"shop/mail.py": "receipt\n", "shop/cart.py": "receipt\n", "shop/new.py": ""})
    shop.git("branch", "-q", "guide")
    refs, objects = shop.git("show-ref"), shop.git("count-objects")
    capsys.readouterr()
    assert main(["check", str(out), "--repo", str(shop.path)]) == 2
    text = capsys.readouterr().out
    assert "Discount (discount): 3 files changed" in text and "Receipt (agent/receipt): 3 files changed" in text and "Guide (guide): 0 files changed" in text
    assert "no branch yet: Cart limit" in text
    assert "Discount changed CHANGELOG.md, which belongs to whoever merges" in text
    assert "Receipt changed shop/cart.py, which belongs to Discount" in text
    assert "Discount: extra.py" in text
    assert "Discount with Receipt: shop/cart.py" in text
    assert (shop.git("show-ref"), shop.git("count-objects"), shop.git("status", "--porcelain")) == (refs, objects, "")


def test_check_when_all_is_well(shop, listed, tmp_path_factory, capsys):
    out = listed.parent / "out"
    main(["plan", str(listed), "--repo", str(shop.path), "-o", str(out)])
    branch(shop, "discount", {"shop/cart.py": "discount\n"})
    branch(shop, "receipt", {"shop/mail.py": "receipt\n"})
    capsys.readouterr()
    assert main(["check", str(out), "--repo", str(shop.path)]) == 0
    assert re.search(r"Left their area\n  nobody\n\nMerges that conflict\n  none\n", capsys.readouterr().out)
    tree = tmp_path_factory.mktemp("tree") / "w"
    shop.git("worktree", "add", "-q", str(tree), "receipt")
    (tree / "shop" / "cart.py").write_text("loose", encoding="utf-8")
    assert main(["check", str(out), "--repo", str(shop.path)]) == 2
    text = capsys.readouterr().out
    assert "1 file changed, 1 not committed" in text and "Receipt changed shop/cart.py, which belongs to Discount" in text


def test_json(shop, listed, capsys):
    main(["plan", str(listed), "--repo", str(shop.path), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["waves"] == [["discount", "receipt"], ["cart-limit", "guide"]]
    assert [p["apart"] for p in data["pairs"] if {p["a"], p["b"]} == {"discount", "cart-limit"}] == [True]


@pytest.mark.parametrize("args, says", [
    (["plan", "none.toml"], "There is no file none.toml"),
    (["check", "nowhere"], "There is no plan at"),
    (["backtest"], "too little history"),
])
def test_mistakes(shop, monkeypatch, capsys, args, says):
    monkeypatch.chdir(shop.path)
    assert main(args) == 1
    assert says in capsys.readouterr().err


def test_no_repository(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert main(["backtest", "--repo", str(tmp_path)]) == 1
    assert "is not in a git repository" in capsys.readouterr().err


def test_a_weak_guess_is_called_weak(project):
    project.save("Start", {"app/users.py": "class UserTable: pass\n"})
    text = plan.show(plan.make([Task("Speed", "Make `UserTable` faster"), Task("Zebra")], Index(Repo(project.path))))
    assert re.search(r"Speed\n      unsure, best guess app/users\.py \d+%\. List files", text)
    assert "Zebra\n      no file could be predicted. List files" in text


def test_a_long_chain_of_tasks():
    tasks = [Task(f"T{n}", after=[f"t{n - 1}"] if n else []) for n in range(600)]
    assert plan.schedule(tasks, set()) == [[f"t{n}"] for n in range(600)]


def test_listed_files_that_do_not_exist_yet(shop):
    index = Index(Repo(shop.path))
    for one, two in (("shop/[id]/page.py", "shop/[id]/page.py"), ("shop", "shop/new.py"), ("api/", "api/users.py"), ("shop/*.py", "shop/new.py")):
        p = plan.make([Task("One", files=[one]), Task("Two", files=[two])], index, threshold=1.0)
        assert len(p.waves) == 2 and p.pairs[0].why[0] in (f"One lists {one} and Two lists {two}", f"{one}: One, listed in the task, does not exist yet. Two, listed in the task, does not exist yet")
    assert len(plan.make([Task("One", files=["shop/new.py"]), Task("Two", files=["shop/newer.py"])], index, threshold=1.0).waves) == 1


def test_listed_but_not_found_is_said(shop, tmp_path_factory, capsys):
    f = tmp_path_factory.mktemp("list") / "t.md"
    f.write_text("## One\nfiles: shop/*.rs, shop/crat.py\n## Two\nfiles: docs/*.{md,rst}, docs/guide.md\n", encoding="utf-8")
    assert main(["plan", str(f), "--repo", str(shop.path)]) == 0
    part = capsys.readouterr().out.split("Listed, but not in the last commit\n")[1].split("\n\n")[0]
    assert part.split("\n") == [
        "  One: shop/*.rs (matches no file)",
        "  One: shop/crat.py (not there. Fine if the task creates it, otherwise check the spelling)",
        "  Two: docs/*.{md,rst} (matches no file. Write one pattern for each choice, {a,b} is not understood)",
    ]
    assert main(["files", str(f), "--repo", str(shop.path)]) == 0
    assert "\n        shop/*.rs  (listed in the task, matches no file)\n" in capsys.readouterr().out
    assert main(["plan", str(f), "--repo", str(shop.path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["absent"][0] == {"task": "one", "file": "shop/*.rs"}
    f.write_text("## One\nfiles: shop/*.py\n", encoding="utf-8")
    assert main(["plan", str(f), "--repo", str(shop.path)]) == 0
    assert "Listed, but" not in capsys.readouterr().out


def test_a_dot_is_the_whole_repository(shop):
    index = Index(Repo(shop.path))
    for other in ("shop/mail.py", "new/file.py"):
        p = plan.make([Task("All", files=["."]), Task("One", files=[other])], index, threshold=1.0)
        assert len(p.waves) == 2 and p.pairs[0].apart
    assert set(index.match(".")) == set(index.files)


def test_a_listed_folder_is_one_line_in_the_briefs(shop):
    p = plan.make([Task("Shop", files=["shop/"]), Task("Guide", files=["docs/guide.md"])], Index(Repo(shop.path)), threshold=1.0)
    assert len(p.waves) == 1
    assert "- shop/\n" in plan.brief(p, "shop") and "- shop/cart.py" not in plan.brief(p, "shop")
    assert "- shop/ (Shop is working on it)\n" in plan.brief(p, "guide") and "- shop/cart.py" not in plan.brief(p, "guide")


def test_a_very_long_name_can_be_written(shop, tmp_path_factory):
    folder = tmp_path_factory.mktemp("list")
    (folder / "t.md").write_text("- " + "word " * 60 + "\n- Other\n", encoding="utf-8")
    assert main(["plan", str(folder / "t.md"), "--repo", str(shop.path), "-o", str(folder / "out")]) == 0
    assert len(list((folder / "out").iterdir())) == 3


def test_files_are_never_written_over(shop, listed, capsys):
    out = listed.parent / "out"
    out.mkdir()
    (out / "wave1-receipt.md").write_text("mine", encoding="utf-8")
    args = ["plan", str(listed), "--repo", str(shop.path), "-o", str(out)]
    assert main(args) == 1
    assert "wave1-receipt.md exists already and is left as it is" in capsys.readouterr().err
    assert [f.name for f in out.iterdir()] == ["wave1-receipt.md"] and (out / "wave1-receipt.md").read_text(encoding="utf-8") == "mine"
    (out / "wave1-receipt.md").unlink()
    assert main(args) == 0 and main(args) == 1
    assert "plan.json exists already" in capsys.readouterr().err


def test_briefs_keep_tabs_and_wide_spaces():
    assert plan.clean("if x:\n\treturn\u3000\u202e".split("\n")[1]) == "\treturn\u3000\\x202e"


@pytest.mark.parametrize("text", ['{"nanugi": 1}', '{"nanugi": 1, "tasks": [{"id": "a"}], "waves": [], "shared": []}'])
def test_damaged_plan(shop, tmp_path_factory, capsys, text):
    f = tmp_path_factory.mktemp("bad") / "plan.json"
    f.write_text(text, encoding="utf-8")
    assert main(["check", str(f), "--repo", str(shop.path)]) == 1
    assert "is damaged" in capsys.readouterr().err


def test_same_plan_from_a_subfolder(shop, listed, capsys):
    shop.git("config", "diff.relative", "true")
    main(["plan", str(listed), "--repo", str(shop.path), "--json"])
    top = capsys.readouterr().out
    main(["plan", str(listed), "--repo", str(shop.path / "docs"), "--json"])
    assert capsys.readouterr().out == top and '"chance"' in top


def test_check_in_a_hostile_repository(project, tmp_path_factory, capsys):
    """Programs named in the repository's config are not run, and cannot hide a conflict. Names may look like options."""
    away = tmp_path_factory.mktemp("away")
    mark = lambda name: f"echo > '{(away / name).as_posix()}'"  # noqa: E731
    project.save("Start", {"문서 폴더/새 파일.txt": "a\n", ".gitattributes": "* filter=x=y merge=m=n diff=d\n"})
    tasks = away / "tasks.toml"
    tasks.write_text('[[task]]\nname = "하나 작업"\nfiles = ["문서 폴더/새 파일.txt"]\n[[task]]\nname = "Two"\nfiles = ["b.txt"]\n', encoding="utf-8")
    assert main(["plan", str(tasks), "--repo", str(project.path), "-o", str(away / "plan")]) == 0
    branch(project, "하나-작업", {"문서 폴더/새 파일.txt": "one\n"})
    branch(project, "side", {"문서 폴더/새 파일.txt": "two\n", "b.txt": "b\n"})
    project.git("update-ref", "refs/heads/--output=x/two", "side")
    tree = away / "tree"
    project.git("worktree", "add", "-q", str(tree), "하나-작업")
    (tree / "문서 폴더" / "새 파일.txt").write_text("999\n", encoding="utf-8", newline="\n")
    for key, value in {
        "filter.x=y.clean": mark("clean") + "; cat", "filter.x=y.smudge": mark("smudge") + "; cat", "filter.x=y.required": "true", "merge.renormalize": "true",
        "merge.m=n.driver": mark("driver"), "diff.d.command": mark("diff"), "diff.d.textconv": mark("textconv"), "diff.external": mark("external"), "core.fsmonitor": mark("monitor"),
    }.items():
        project.git("config", key, value)
    hooks = project.path / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    for name in ("post-index-change", "reference-transaction", "post-checkout"):
        (hooks / name).write_text("#!/bin/sh\n" + mark(name) + "\n", encoding="utf-8", newline="\n")
        (hooks / name).chmod(0o755)

    def state():
        git = project.path / ".git"
        return {p.relative_to(git): p.read_bytes() for p in git.rglob("*") if p.is_file()}, sorted(p.name for p in project.path.iterdir()), sorted(p.name for p in tree.iterdir())

    before, seen = state(), {p.name for p in away.iterdir()}
    capsys.readouterr()
    assert main(["check", str(away / "plan"), "--repo", str(project.path), "--base", "main"]) == 2
    text = capsys.readouterr().out
    assert "하나 작업 (하나-작업): 1 file changed, 1 not committed" in text and "Two (--output=x/two): 2 files changed" in text
    assert "Two changed 문서 폴더/새 파일.txt, which belongs to 하나 작업" in text
    assert "하나 작업 with Two: 문서 폴더/새 파일.txt" in text
    assert state() == before and {p.name for p in away.iterdir()} == seen


def test_partial_clone_stays_offline(shop, listed, tmp_path_factory, capsys):
    shop.git("config", "uploadpack.allowFilter", "true")
    copy = tmp_path_factory.mktemp("copy") / "c"
    shop.git("clone", "-q", "--no-checkout", "--filter=blob:none", shop.path.as_uri(), str(copy))
    count = shop.git("-C", str(copy), "count-objects", "-v")
    assert main(["plan", str(listed), "--repo", str(copy)]) == 0
    assert "4 tasks, " in capsys.readouterr().out
    assert shop.git("-C", str(copy), "count-objects", "-v") == count


@pytest.mark.skipif(os.name == "nt", reason="a colon is not allowed in Windows folder names")
def test_check_in_a_folder_with_a_colon(tmp_path):
    (tmp_path / 'a:"b').mkdir()
    repo = Project(tmp_path / 'a:"b')
    repo.save("Start", {"a.txt": "a\n"})
    branch(repo, "one", {"a.txt": "1\n"})
    branch(repo, "two", {"a.txt": "2\n"})
    assert Repo(repo.path).conflicts("one", "two") == ["a.txt"]
