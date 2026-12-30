import pytest

from nanugi.git import NanugiError
from nanugi.tasks import Task, load


def read(tmp_path, text, name="t.md"):
    (tmp_path / name).write_text(text, encoding="utf-8")
    return load(tmp_path / name)


def test_toml(tmp_path):
    a, b = read(tmp_path, '[[task]]\nname = "Fix login"\nfiles = "a.py"\nminutes = 30\n[[task]]\nname = "문서 쓰기"\nafter = ["fix login"]\n', "t.toml")
    assert (a.id, a.files, a.minutes) == ("fix-login", ["a.py"], 30)
    assert (b.id, b.after, b.minutes) == ("문서-쓰기", ["fix-login"], None)


def test_markdown_headings(tmp_path):
    a, b = read(tmp_path, "# Plan\nintro\n## Fix login\nUse `check()`.\n- a detail\n```\n## not a task\n```\nfiles: a.py, `b/*.py`\n\n## Write docs ##\n- after: Fix login\n- minutes: 15\n")
    assert a.name == "Fix login" and a.files == ["a.py", "b/*.py"] and "a detail" in a.description and "## not a task" in a.description
    assert b.name == "Write docs" and b.after == ["fix-login"] and b.minutes == 15


def test_markdown_list(tmp_path):
    a, b = read(tmp_path, "- [ ] Fix login: the token expires\n  files: a.py\n- [x] Write docs\n  after: Fix login\n")
    assert (a.name, a.description, a.files) == ("Fix login", "the token expires", ["a.py"])
    assert (b.name, b.after) == ("Write docs", ["fix-login"])


def test_markdown_items_below_a_key(tmp_path):
    text = "## Fix login\nfiles:\n- a.py\n\n- `lib/*.py`\nafter:\n  - Write docs\nSteps\n- b.py\n## Write docs\nfiles:\n- a.py: the entry point\n"
    a, b = read(tmp_path, text)
    assert (a.files, a.after, a.description) == (["a.py", "lib/*.py"], ["write-docs"], "Steps\n- b.py")
    assert (b.files, b.description) == ([], "- a.py: the entry point")
    a, b = read(tmp_path, "- Fix login\n  files:\n  - a.py\n- Write docs\n")
    assert (a.files, b.name, b.files) == (["a.py"], "Write docs", [])


def test_long_names_fit_a_file_name():
    a, b, c = Task("word " * 60 + "one"), Task("word " * 60 + "two"), Task("장바구니 할인 " * 30)
    assert a.id != b.id and a.id == Task(a.name.upper()).id
    assert all(len(t.id.encode()) < 120 and "--" not in t.id for t in (a, b, c)) and c.id.startswith("장바구니-할인-")
    assert Task("a" * 120).id == "a" * 120


@pytest.mark.parametrize("text, says", [
    ("", "has no tasks"),
    ("[[task]]\n", "Task 1 has no name"),
    ("[[task]]\nname='a'\nfile='x'", "unknown key: file"),
    ("[[task]]\nname='a'\nafter=['b']", "no task has that name"),
    ("[[task]]\nname='a'\nafter=['b']\n[[task]]\nname='b'\nafter=['a']", "wait for each other in a circle: a, b"),
    ("[[task]]\nname='a b'\n[[task]]\nname='A-b'", "Two tasks have the name"),
    ("[[task]]\nname='a'\nminutes=0", "above 0"),
    ("[[task]]\nname='a'\nfiles=[1]", "list of strings"),
    ("[task]\nname='a'", "two brackets"),
    ("task = [1]", "two brackets"),
    ("[[task", "not valid TOML"),
])
def test_mistakes_are_explained(tmp_path, text, says):
    with pytest.raises(NanugiError, match=says.replace("[", r"\[")):
        read(tmp_path, text, "t.toml")


def test_paths_are_written_one_way(tmp_path):
    assert read(tmp_path, "- One\n  files: ./a/b.py, c\\d.py\n")[0].files == ["a/b.py", "c/d.py"]
    assert read(tmp_path, "- One\n  files: ./, src/*.{ts,tsx}, b.py\n")[0].files == [".", "src/*.{ts,tsx}", "b.py"]
    assert read(tmp_path, "[[task]]\nname='a'\nfiles=['', ' a.py ', '.']", "t.toml")[0].files == ["a.py", "."]
