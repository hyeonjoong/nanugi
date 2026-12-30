"""Reading the task list."""
from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .git import NanugiError


@dataclass
class Task:
    name: str
    description: str = ""
    files: list[str] = field(default_factory=list)
    after: list[str] = field(default_factory=list)
    minutes: float | None = None

    @property
    def text(self) -> str:
        return f"{self.name}\n{self.description}"

    @property
    def id(self) -> str:
        full = re.sub(r"[^\w]+", "-", self.name.lower()).strip("-") or "task"
        raw = full.encode("utf-8", "replace")
        if len(raw) <= 120:
            return full
        # It names a file and a branch, and file systems stop at 255 bytes. The hash keeps long names with the same start apart.
        return raw[:100].decode("utf-8", "ignore").rstrip("-") + "-" + hashlib.sha256(raw).hexdigest()[:8]


_HEAD = re.compile(r"^#{2,6}\s+(.+?)\s*#*$")
_ITEM = re.compile(r"^(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(.+)$")
_KEY = re.compile(r"^\s*(?:[-*+]\s+)?(files|after|minutes)\s*:\s*(.*)$", re.I)


def load(path: str | Path) -> list[Task]:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise NanugiError(f"There is no file {path}.") from None
    except UnicodeDecodeError:
        raise NanugiError(f"{path} is not UTF-8 text.") from None
    tasks = _toml(text, path) if path.suffix.lower() == ".toml" else _markdown(text)
    if not tasks:
        raise NanugiError(f"{path} has no tasks. Use [[task]] tables in TOML, or ## headings or list items in Markdown.")
    return check(tasks)


def _toml(text: str, path: Path) -> list[Task]:
    try:
        rows = tomllib.loads(text).get("task", [])
    except tomllib.TOMLDecodeError as e:
        raise NanugiError(f"{path} is not valid TOML: {e}") from None
    if not isinstance(rows, list):
        raise NanugiError("Write [[task]] with two brackets on each side.")
    out = []
    for n, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise NanugiError("Write [[task]] with two brackets on each side.")
        extra = set(row) - {"name", "description", "files", "after", "minutes"}
        if extra:
            raise NanugiError(f"Task {n} has an unknown key: {', '.join(sorted(extra))}.")
        if not isinstance(row.get("name"), str) or not row["name"].strip():
            raise NanugiError(f"Task {n} has no name.")
        lists = {}
        for key in ("files", "after"):
            v = row.get(key, [])
            v = [v] if isinstance(v, str) else v
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise NanugiError(f'In task "{row["name"]}", {key} must be a list of strings.')
            lists[key] = v
        out.append(Task(row["name"].strip(), str(row.get("description", "")).strip(), minutes=_minutes(row.get("minutes"), row["name"]), **lists))
    return out


def _minutes(v, name) -> float | None:
    if v is None or v == "":
        return None
    try:
        m = float(v)
    except (TypeError, ValueError):
        m = 0
    if isinstance(v, bool) or not 0 < m < 1e6:
        raise NanugiError(f'In task "{name}", minutes must be a number above 0.')
    return m


def _markdown(text: str) -> list[Task]:
    lines, fence = [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
        lines.append((line, fence))
    headings = any(_HEAD.match(line) and not f for line, f in lines)
    out: list[Task] = []
    under = None  # "files:" or "after:" with nothing behind it, so the items below belong to it
    for line, fenced in lines:
        m = None if fenced else (_HEAD if headings else _ITEM).match(line)
        if m:
            name, _, rest = (m.group(1), "", "") if headings else m.group(1).partition(": ")
            out.append(Task(name.strip().strip("*").strip(), rest.strip()))
            under = None
            continue
        if not out:
            continue
        t, k = out[-1], None if fenced else _KEY.match(line)
        item = None if fenced or k or not under else _ITEM.match(line.strip())
        if item and (under == "after" or not re.search(r"\s", item.group(1).strip())):
            getattr(t, under).append(item.group(1).strip().strip("`"))
            continue
        if line.strip():
            under = None
        if k:
            key, value = k.group(1).lower(), k.group(2)
            under = key if key != "minutes" and not value.strip() else None
            if key == "minutes":
                t.minutes = _minutes(value.strip(), t.name)
            else:
                getattr(t, key).extend(x.strip().strip("`") for x in re.split(r",(?![^{}]*\})", value) if x.strip().strip("`"))
        elif line.strip():
            t.description = f"{t.description}\n{line.strip()}".strip()
    return out


def check(tasks: list[Task]) -> list[Task]:
    ids: dict[str, Task] = {}
    for t in tasks:
        if t.id in ids:
            raise NanugiError(f'Two tasks have the name "{t.name}" or one that differs only in punctuation.')
        ids[t.id] = t
    for t in tasks:
        t.files = [f.strip().replace("\\", "/").removeprefix("./") or "." for f in t.files if f.strip()]
        after = []
        for a in t.after:
            other = ids.get(Task(a).id)
            if not other:
                raise NanugiError(f'"{t.name}" comes after "{a}", but no task has that name.')
            after.append(other.id)
        t.after = after
    done: set[str] = set()
    while len(done) < len(tasks):
        ready = [t.id for t in tasks if t.id not in done and set(t.after) <= done]
        if not ready:
            raise NanugiError("These tasks wait for each other in a circle: " + ", ".join(t.name for t in tasks if t.id not in done) + ".")
        done |= set(ready)
    return tasks
