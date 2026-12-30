"""Read-only access to a repository through the git command."""
from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


class NanugiError(Exception):
    """A problem the user can fix. The message is shown as it is."""


@dataclass
class Commit:
    sha: str
    subject: str
    files: list[str]
    parents: list[str] = field(default_factory=list)
    body: str = ""


# No optional locks and no file watcher, so reading never writes to the repository.
# diff.relative would drop everything outside the current folder.
SAFE = ["--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.quotePath=false", "-c", "log.showSignature=false", "-c", "diff.relative=false"]
# What to use instead of the programs that a repository's own config names. Git's own text merge replaces a merge driver.
INSTEAD = {"clean": "", "smudge": "", "process": "", "required": "false", "driver": "git merge-file -q --marker-size=%L %A %O %B || exit 1"}


class Repo:
    def __init__(self, path: str | Path = "."):
        self.path = Path(path)
        self._quiet: dict[str, str] | None = None
        if not self.path.is_dir():
            raise NanugiError(f"There is no folder {path}.")
        top = self.run("rev-parse", "--git-dir", ok=(0, 128))
        if top.returncode:
            raise NanugiError(f"{path} is not in a git repository.")

    def run(self, *args: str, ok=(0,), data: bytes | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
        if args[0] in ("status", "merge-tree"):  # the only commands here that can start filters or merge drivers
            env = {**(env or {}), **self._no_programs()}
        try:
            full = {**os.environ, **(env or {}), "LC_ALL": "C", "GIT_NO_LAZY_FETCH": "1"}  # a partial clone would go to the network
            p = subprocess.run(["git", *SAFE, "-C", str(self.path), *args], input=data, capture_output=True, env=full)
        except FileNotFoundError:
            raise NanugiError("The git command was not found.") from None
        if p.returncode not in ok:
            raise NanugiError(f"git {args[0]} failed: {p.stderr.decode('utf-8', 'replace').strip()[:300]}")
        return p

    def text(self, *args: str, **kw) -> str:
        return self.run(*args, **kw).stdout.decode("utf-8", "replace")

    def _no_programs(self) -> dict[str, str]:
        """Settings that switch off the filters and merge drivers named in the repository's own config. The user's own stay."""
        if self._quiet is None:
            got = self.text("config", "--show-scope", "--null", "--name-only", "--get-regexp", r"^(filter|merge)\..*\.(clean|smudge|process|required|driver)$", ok=(0, 1)).split("\0")
            keys = sorted({key for scope, key in zip(got[::2], got[1::2], strict=False) if scope in ("local", "worktree")})
            n = int(os.environ.get("GIT_CONFIG_COUNT") or 0)
            self._quiet = {"GIT_CONFIG_COUNT": str(n + len(keys))} if keys else {}
            for i, key in enumerate(keys, n):
                self._quiet |= {f"GIT_CONFIG_KEY_{i}": key, f"GIT_CONFIG_VALUE_{i}": INSTEAD[key.rpartition(".")[2]]}
        return self._quiet

    def commit(self, ref: str) -> str:
        p = self.run("rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}", ok=(0, 1, 128))
        if p.returncode:
            raise NanugiError(f"There is no commit or branch named {ref}." if ref != "HEAD" else "This repository has no commits yet.")
        return p.stdout.decode().strip()

    def files(self, rev: str) -> dict[str, tuple[str, int]]:
        """Path to (blob id, size). Submodules, links, names with control characters and files a partial clone lacks are left out."""
        out = {}
        for rec in self.text("ls-tree", "-r", "-l", "-z", "--full-tree", rev).split("\0"):
            if rec:
                meta, path = rec.split("\t", 1)
                mode, kind, sha, size = meta.split()
                if kind == "blob" and mode != "120000" and path.isprintable() and size.isdecimal():
                    out[path] = (sha, int(size))
        return out

    def blobs(self, shas: list[str]) -> dict[str, str]:
        if not shas:
            return {}
        raw = self.run("cat-file", "--batch", data=("\n".join(shas) + "\n").encode()).stdout
        out, i = {}, 0
        for sha in shas:
            end = raw.index(b"\n", i)
            if raw[i:end].endswith(b" missing"):
                i = end + 1
                continue
            size = int(raw[i:end].split()[2])
            out[sha] = raw[end + 1 : end + 1 + size].decode("utf-8", "replace")
            i = end + size + 2
        return out

    def log(self, rev: str, limit: int, *extra: str) -> list[Commit]:
        """Newest first. A rename counts as a change to both names."""
        raw = self.text("log", f"-n{limit}", "--no-renames", "--name-only", "-z", "--format=%x01%H%x02%P%x02%s%x02%b%x02", *extra, rev, "--")
        out = []
        for rec in raw.split("\x01")[1:]:
            part = rec.split("\x02")
            if len(part) == 5:
                out.append(Commit(part[0], part[2], [f for f in (x.strip("\n") for x in part[4].split("\0")) if f], part[1].split(), part[3]))
        return out

    def changed(self, base: str, tip: str) -> list[str]:
        """Files changed on tip since it left base."""
        return [f for f in self.text("diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", f"{base}...{tip}", "--").split("\0") if f]

    def conflicts(self, a: str, b: str) -> list[str]:
        """Files that conflict when a and b are merged. The trial merge goes to a temporary object store."""
        objects = Path(self.text("rev-parse", "--path-format=absolute", "--git-path", "objects").strip())
        with tempfile.TemporaryDirectory(prefix="nanugi-") as tmp:
            old = os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES")
            own = str(objects)
            if os.pathsep in own or own.startswith('"'):
                own = '"' + own.replace("\\", "\\\\").replace('"', '\\"') + '"'
            env = {"GIT_OBJECT_DIRECTORY": tmp, "GIT_ALTERNATE_OBJECT_DIRECTORIES": os.pathsep.join([own] + ([old] if old else []))}
            p = self.run("merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", a, b, ok=(0, 1, 129), env=env)
        if p.returncode == 129:
            raise NanugiError("Trying a merge without touching a branch needs git 2.38 or newer.")
        return [f for f in p.stdout.decode("utf-8", "replace").split("\0")[1:] if f] if p.returncode else []

    def worktrees(self) -> dict[str, Path]:
        """Branch name to worktree folder."""
        out, folder = {}, None
        for line in self.text("worktree", "list", "--porcelain").splitlines():
            if line.startswith("worktree "):
                folder = Path(line[9:])
            elif line.startswith("branch refs/heads/") and folder and folder.is_dir():
                out[line[18:]] = folder
        return out
