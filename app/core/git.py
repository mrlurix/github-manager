"""Local git: running the git installed on this machine, and reading its output.

Qt-free on purpose, like the rest of ``app.core``: every rule in here is
testable without a window.

Nothing here ever puts a credential in a command argument. Arguments are
visible to every process on the machine through ``ps``; an environment
variable belongs to the child alone. git is handed a credential helper that
names the variable rather than the value, and the helper is the only mechanism
that can answer the username and the password differently - which GitHub
requires, because a personal access token sent as the username is rejected.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .github_api import validate_branch_name
from .local_files import LocalFile, LocalFileError, LocalFiles, TextDocument

#: The variable the credential helper reads. Set on the child only.
TOKEN_ENV = "GHM_GIT_TOKEN"

#: ``$1`` is the action git passes a helper, not the prompt, so this declares
#: both fields instead of branching on what was asked for.
CREDENTIAL_HELPER = (
    "!f() { echo username=x-access-token; echo password=$GHM_GIT_TOKEN; }; f"
)

#: Records separated by 0x1e and fields by 0x1f. A commit subject can contain
#: a newline, so a line-based format would let one commit's subject be read as
#: the start of the next commit.
_LOG_FORMAT = "--pretty=format:%H%x1f%an%x1f%aI%x1f%s%x1e"


class GitNotFound(RuntimeError):
    """git is not installed, or is not on PATH."""


class GitError(RuntimeError):
    """A git command that ran and did not succeed."""

    def __init__(
        self,
        message: str,
        *,
        command: tuple[str, ...] = (),
        returncode: int | None = None,
        stderr: str = "",
    ) -> None:
        super().__init__(message)
        self.command = tuple(command)
        self.returncode = returncode
        self.stderr = stderr or ""


class NoUpstream(GitError):
    """The current branch is not tracking a remote branch."""


@dataclass(frozen=True)
class FileChange:
    path: str
    status: str
    staged: bool = False


@dataclass
class GitStatus:
    branch: str = ""
    upstream: str = ""
    ahead: int = 0
    behind: int = 0
    detached: bool = False
    staged: list[FileChange] = field(default_factory=list)
    unstaged: list[FileChange] = field(default_factory=list)
    untracked: list[FileChange] = field(default_factory=list)
    conflicted: list[FileChange] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not (self.staged or self.unstaged or self.untracked or self.conflicted)

    @property
    def changes(self) -> list[FileChange]:
        return [*self.conflicted, *self.staged, *self.unstaged, *self.untracked]


@dataclass(frozen=True)
class Commit:
    sha: str
    author: str
    date: str
    subject: str

    @property
    def short(self) -> str:
        return self.sha[:7]


def _child_env(token: str = "") -> dict[str, str]:
    """The environment a git command runs in.

    Inherited, because git needs PATH, HOME, SystemRoot and the Windows
    application folders to work at all. The three variables that would point a
    command at a different repository than the one the user selected are
    removed, and a terminal prompt is refused: this process has no terminal to
    answer it.
    """
    env = dict(os.environ)
    for inherited in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(inherited, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    if token:
        env[TOKEN_ENV] = token
    else:
        env.pop(TOKEN_ENV, None)
    return env


def check_clone_source(source: str) -> str:
    """Refuse a clone source that can run a command or read the disk.

    git treats a URL as a transport. ``ext::`` runs an arbitrary command,
    ``file://`` reads anything the process can read, and ``ssh://`` would
    bypass the token handling entirely. The only transports this application
    needs are https and a local folder, so everything else is refused by name
    rather than by a list of the ones that are known to be dangerous.
    """
    scheme = urlsplit(source).scheme.lower()
    if len(scheme) == 1:
        # C:\repo or C:/repo on Windows: the drive letter parses as a scheme.
        return source
    if scheme in {"", "http", "https"}:
        return source
    raise GitError(
        f"Refusing to clone from {scheme}:// - only https addresses and local "
        "folders are allowed."
    )


def parse_status(raw: str) -> GitStatus:
    """Read ``git status --porcelain=v2 --branch -z``.

    ``-z`` is not decoration: without it git quotes any path containing a
    space, a quote or a non-ASCII character, and the quoting would have to be
    undone by hand. With it the paths arrive as they are.

    The reason this is a while loop rather than a for loop is the rename
    record: its original path follows as its own NUL-terminated record, so a
    plain iteration would treat that path as a record of its own and lose the
    file after it.
    """
    status = GitStatus()
    records = raw.split("\0")
    index = 0
    while index < len(records):
        record = records[index]
        index += 1
        if not record:
            continue

        if record.startswith("# branch.head "):
            head = record[len("# branch.head ") :]
            status.detached = head == "(detached)"
            status.branch = "" if status.detached else head
        elif record.startswith("# branch.upstream "):
            status.upstream = record[len("# branch.upstream ") :]
        elif record.startswith("# branch.ab "):
            for token in record[len("# branch.ab ") :].split():
                try:
                    if token.startswith("+"):
                        status.ahead = int(token[1:])
                    elif token.startswith("-"):
                        status.behind = int(token[1:])
                except ValueError:
                    continue
        elif record.startswith("1 "):
            parts = record.split(" ", 8)
            if len(parts) == 9:
                _record_change(status, parts[1], parts[8])
        elif record.startswith("2 "):
            parts = record.split(" ", 9)
            # The original path is the next record. Consume it whether or not
            # this record parsed, so it can never be read as a change.
            if index < len(records):
                index += 1
            if len(parts) == 10:
                _record_change(status, parts[1], parts[9])
        elif record.startswith("u "):
            parts = record.split(" ", 10)
            if len(parts) == 11:
                status.conflicted.append(
                    FileChange(path=parts[10], status="U", staged=False)
                )
        elif record.startswith("? "):
            status.untracked.append(
                FileChange(path=record[2:], status="?", staged=False)
            )

    return status


def _record_change(status: GitStatus, xy: str, path: str) -> None:
    """Sort one porcelain-v2 change into its staged or unstaged group."""
    index_state = xy[0] if len(xy) > 0 else "."
    worktree_state = xy[1] if len(xy) > 1 else "."
    if index_state not in {".", " "}:
        status.staged.append(FileChange(path=path, status=index_state, staged=True))
    if worktree_state not in {".", " "}:
        status.unstaged.append(FileChange(path=path, status=worktree_state, staged=False))


def parse_log(raw: str) -> list[Commit]:
    commits: list[Commit] = []
    for record in raw.split("\x1e"):
        record = record.strip("\r\n")
        if not record:
            continue
        parts = record.split("\x1f")
        if len(parts) < 4:
            continue
        commits.append(
            Commit(
                sha=parts[0].strip(),
                author=parts[1],
                date=parts[2],
                # A subject containing the field separator would otherwise be
                # truncated at it.
                subject="\x1f".join(parts[3:]),
            )
        )
    return commits


class Git:
    """A git executable on this machine."""

    def __init__(self, executable: str | None = None) -> None:
        # ``None`` means "find one"; an empty string means "there is none".
        # Conflating the two made an explicitly absent git silently resolve to
        # whichever git happened to be on PATH, which is the opposite of what
        # the caller asked for.
        self.executable = executable if executable is not None else (shutil.which("git") or "")

    @classmethod
    def locate(cls) -> "Git | None":
        found = shutil.which("git")
        return cls(found) if found else None

    @property
    def available(self) -> bool:
        return bool(self.executable)

    def version(self) -> str:
        return self.run(["--version"]).strip()

    def run(
        self,
        args: list[str] | tuple[str, ...],
        cwd: Path | str | None = None,
        *,
        token: str = "",
        timeout: int = 120,
    ) -> str:
        if not self.executable:
            raise GitNotFound("git is not installed, or is not on PATH")

        command = [self.executable]
        if token:
            # The empty helper first clears the list, so a credential helper the
            # user has configured globally - which may open a GUI prompt - is
            # not consulted before ours.
            command += [
                "-c",
                "credential.helper=",
                "-c",
                f"credential.helper={CREDENTIAL_HELPER}",
            ]
        command += [str(item) for item in args]

        options: dict[str, object] = {}
        if sys.platform == "win32":
            # A windowed application has no console of its own; without this
            # every git call flashes a black window.
            options["creationflags"] = subprocess.CREATE_NO_WINDOW

        try:
            completed = subprocess.run(
                command,
                cwd=str(cwd) if cwd else None,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_child_env(token),
                timeout=timeout,
                **options,
            )
        except FileNotFoundError as exc:
            raise GitNotFound(f"git could not be started: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise GitError(
                f"git took longer than {timeout} seconds",
                command=tuple(command),
            ) from exc

        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise GitError(
                detail or f"git exited with {completed.returncode}",
                command=tuple(command),
                returncode=completed.returncode,
                stderr=completed.stderr or "",
            )
        return completed.stdout


class GitRepo:
    """A working tree on disk."""

    def __init__(self, path: Path | str, git: Git | None = None, *, token: str = "") -> None:
        self.path = Path(path)
        self.git = git if git is not None else (Git.locate() or Git())
        self.token = token

    def is_repo(self) -> bool:
        """True only when ``path`` is the root of a working tree.

        ``--show-toplevel`` answers from a subfolder too, so the answer is
        compared with the folder the user chose: attaching a subfolder and then
        showing it as a repository of its own would be a quiet lie about which
        working tree is being read.
        """
        try:
            top = self.git.run(
                ["rev-parse", "--show-toplevel"], cwd=self.path, timeout=30
            ).strip()
        except (GitError, GitNotFound):
            return False
        if not top:
            return False
        try:
            return os.path.normcase(str(Path(top).resolve())) == os.path.normcase(
                str(self.path.resolve())
            )
        except OSError:
            return False

    def status(self) -> GitStatus:
        raw = self.git.run(
            ["status", "--porcelain=v2", "--branch", "-z"],
            cwd=self.path,
            timeout=60,
        )
        return parse_status(raw)

    def log(self, limit: int = 50) -> list[Commit]:
        try:
            raw = self.git.run(
                ["log", f"-{max(1, int(limit))}", _LOG_FORMAT],
                cwd=self.path,
                timeout=60,
            )
        except GitError as exc:
            # A branch with no commits yet is a repository whose history is
            # empty, which is not the same thing as a failure. Anything else is
            # a failure and must not be reported as an empty history.
            if "does not have any commits" in str(exc):
                return []
            raise
        return parse_log(raw)

    def remotes(self) -> dict[str, str]:
        raw = self.git.run(["remote", "-v"], cwd=self.path, timeout=30)
        found: dict[str, str] = {}
        for line in raw.splitlines():
            parts = line.split()
            if len(parts) >= 2:
                found.setdefault(parts[0], parts[1])
        return found

    def upstream(self) -> str:
        try:
            return self.git.run(
                ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
                cwd=self.path,
                timeout=30,
            ).strip()
        except GitError:
            return ""

    def _local_files(self) -> LocalFiles:
        return LocalFiles(
            self.path,
            lambda args: self.git.run(args, cwd=self.path, timeout=60),
        )

    def _git_path(self, path: str) -> str:
        self._local_files().validate(path)
        return path.replace("\\", "/")

    def files(self) -> list[LocalFile]:
        return self._local_files().list()

    def read_file(self, path: str) -> TextDocument:
        return self._local_files().read(path)

    def write_file(
        self, path: str, text: str, encoding: str, expected_digest: str
    ) -> TextDocument:
        return self._local_files().write(path, text, encoding, expected_digest)

    def diff(self, path: str = "", *, staged: bool = False) -> str:
        args = ["diff", "--no-ext-diff", "--no-textconv"]
        if staged:
            args.append("--cached")
        if path:
            args += ["--", self._git_path(path)]
        return self.git.run(args, cwd=self.path, timeout=60)

    def stage(self, paths: list[str]) -> str:
        checked = [self._git_path(path) for path in paths]
        if not checked:
            raise GitError("Choose at least one file to stage.")
        return self.git.run(["add", "-A", "--", *checked], cwd=self.path, timeout=60)

    def unstage(self, paths: list[str]) -> str:
        checked = [self._git_path(path) for path in paths]
        if not checked:
            raise GitError("Choose at least one file to unstage.")
        return self.git.run(
            ["restore", "--staged", "--", *checked], cwd=self.path, timeout=60
        )

    def discard(self, path: str) -> str:
        checked = self._git_path(path)
        if any(change.path == checked for change in self.status().untracked):
            self._local_files().delete(checked, "")
            return f"Deleted untracked file {checked}"
        return self.git.run(["restore", "--", checked], cwd=self.path, timeout=60)

    def commit(self, message: str, *, amend: bool = False) -> str:
        text = (message or "").strip()
        if not text:
            raise GitError("A commit message is required.")
        args = ["commit", "-m", text]
        if amend:
            args.append("--amend")
        return self.git.run(args, cwd=self.path, timeout=120)

    def branches(self) -> tuple[str, list[str]]:
        status = self.status()
        current = "(detached HEAD)" if status.detached else (status.branch or "(no branch)")
        raw = self.git.run(["branch", "--format=%(refname:short)"], cwd=self.path, timeout=30)
        names = [line.strip() for line in raw.splitlines() if line.strip()]
        return current, names

    def create_branch(self, name: str) -> str:
        checked = validate_branch_name(name)
        return self.git.run(["branch", checked], cwd=self.path, timeout=60)

    def checkout(self, name: str) -> str:
        checked = validate_branch_name(name)
        if not self.status().clean:
            raise GitError(
                "The working tree has changes. Commit or stash them before switching branches."
            )
        return self.git.run(["checkout", checked], cwd=self.path, timeout=60)

    def stash(self, message: str = "") -> str:
        args = ["stash", "push"]
        if message:
            args += ["-m", message]
        return self.git.run(args, cwd=self.path, timeout=60)

    def stashes(self) -> list[str]:
        try:
            raw = self.git.run(["stash", "list"], cwd=self.path, timeout=30)
        except GitError:
            return []
        return [line for line in raw.splitlines() if line.strip()]

    def stash_pop(self, index: int = 0) -> str:
        ref = f"stash@{{{index}}}"
        applied = self.git.run(["stash", "apply", ref], cwd=self.path, timeout=60)
        self.git.run(["stash", "drop", ref], cwd=self.path, timeout=60)
        return applied

    def stash_drop(self, index: int = 0) -> str:
        ref = f"stash@{{{index}}}"
        return self.git.run(["stash", "drop", ref], cwd=self.path, timeout=60)

    def fetch(self) -> str:
        return self.git.run(
            ["fetch", "--prune"], cwd=self.path, token=self.token, timeout=600
        )

    def pull(self) -> str:
        """Fast-forward only.

        ``--no-rebase`` overrides a user's ``pull.rebase`` so the behaviour is
        the same on every machine. ``--ff-only`` is the important one: a merge
        commit created behind the user's back, in a tool whose point is that it
        shows what it is about to do, is worse than a refusal.
        """
        status = self.status()
        if status.detached:
            raise GitError(
                "This repository is on a detached HEAD, so there is no branch to "
                "pull into. Check out a branch first."
            )
        if not status.upstream:
            raise NoUpstream(
                "This branch has no upstream yet, so there is nothing to pull from. "
                "Push it once, or set an upstream with "
                "git branch --set-upstream-to=<remote>/<branch>."
            )
        return self.git.run(
            ["pull", "--ff-only", "--no-rebase"],
            cwd=self.path,
            token=self.token,
            timeout=600,
        )

    def push(self) -> str:
        status = self.status()
        if status.detached:
            raise GitError(
                "This repository is on a detached HEAD, so there is no branch to "
                "push. Check out a branch first."
            )
        if not status.branch:
            raise GitError("The current branch has no name, so there is nothing to push.")
        if status.upstream:
            args = ["push"]
        else:
            # No upstream: name the remote and the branch, and record the
            # upstream so the next push needs nothing.
            args = ["push", "-u", "origin", status.branch]
        return self.git.run(args, cwd=self.path, token=self.token, timeout=600)

    @classmethod
    def clone(
        cls,
        source: str,
        destination: Path | str,
        *,
        git: Git | None = None,
        token: str = "",
        timeout: int = 1800,
    ) -> "GitRepo":
        """A full clone.

        Shallow is wrong here: a depth-1 clone cannot be pushed safely, its
        history is truncated, and the next wave needs real history to diff
        against.
        """
        runner = git if git is not None else (Git.locate() or Git())
        check_clone_source(source)
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        # ``--`` so a source beginning with a dash is read as an address and
        # not as an option.
        runner.run(
            ["clone", "--", source, str(target)],
            token=token,
            timeout=timeout,
        )
        return cls(target, runner, token=token)
