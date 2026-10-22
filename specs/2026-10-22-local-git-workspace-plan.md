# Local Git Workspace Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give GitHub Manager a real local working tree — clone or attach a repository, see its branch, ahead/behind, changes and commits, and pull or push it — without putting the token in a command line or on disk.

**Architecture:** Two Qt-free modules (`app/core/git.py`, `app/core/workspace.py`) plus one tab widget (`app/ui/pages/repo_local.py`). The git layer runs the `git` already installed on the machine, parses `--porcelain=v2 -z` and a delimited log format, and passes the token through the child process's environment to a credential helper that names the variable rather than the value. The registry stores `owner/name → absolute path` in `settings.json`; cloning and attaching are the same operation on it.

**Tech Stack:** Python 3.11+, PySide6 for the tab, the system `git` binary, no new dependencies.

**Spec:** `specs/2026-10-22-local-git-workspace-design.md`

## Global Constraints

- **No new runtime dependencies.** `requirements.txt` is unchanged; git is the system binary, reached through `shutil.which("git")`.
- **The token never appears in a command argument and never in `.git/config`.** It travels in the child process's `GHM_GIT_TOKEN` environment variable only. A credential helper of the form `!f() { echo username=x-access-token; echo password=$GHM_GIT_TOKEN; }; f` reads it.
- **`GIT_TERMINAL_PROMPT=0` on every child.** The application is a GUI with no terminal; a command that waits for a prompt hangs forever.
- **`GIT_DIR`, `GIT_WORK_TREE` and `GIT_INDEX_FILE` are removed from the child environment.** Inherited from a shell they would silently point every command at a different repository.
- **Windows: `CREATE_NO_WINDOW` on every child**, or every git call flashes a console.
- **`app/core/` stays Qt-free.** No `PySide6` import in `git.py` or `workspace.py`.
- **Every failure shows git's own stderr**, not a paraphrase.
- **Wave 1 is read and sync only.** No editing, diff, stage or commit.
- **Do not change existing behaviour of the Repository page** beyond appending a tab.
- Current version is `1.7.0` in `app/config.py`; this plan ends at `1.8.0`.

---

### Task 1: The workspace registry and the settings field

**Files:**
- Modify: `app/config.py:111-192`
- Create: `app/core/workspace.py`
- Create: `tests/git_test.py`
- Modify: `tests/run_all_tests.py:15-28`

**Interfaces:**
- Consumes: `app.config.ConfigStore`, `app.config.data_dir`
- Produces:
  - `Settings.local_repos: dict[str, str]`
  - `workspace.RegistryError(ValueError)`
  - `workspace.default_root() -> Path`
  - `workspace.clone_destination(full_name: str, root: Path | None = None) -> Path`
  - `workspace.clone_url_for(clone_url: str, full_name: str) -> str`
  - `workspace.Workspace(config)` with `.all()`, `.path_for(full_name)`, `.is_registered(full_name)`, `.attach(full_name, path) -> Path`, `.detach(full_name)`

- [ ] **Step 1: Write the failing test**

Create `tests/git_test.py` with the workspace section:

```python
"""Local git workspace tests.

No network and no mocking of git itself: a real repository is built in a
temporary directory with the git on this machine, because the thing most likely
to break is not our logic but our reading of git's output format.

The one place a network listener is used is the authentication test, where a
local HTTP server stands in for GitHub and records the Authorization header it
receives. That asserts the exact pair on the wire instead of assuming it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "tests"))
sys.path.insert(0, str(_ROOT))

from _bootstrap import ensure_importable  # noqa: E402

ensure_importable()

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    (PASSED if condition else FAILED).append(name)
    print(
        f"[{'PASS' if condition else 'FAIL'}] {name}"
        + (f" -> {detail}" if detail and not condition else "")
    )


def test_workspace() -> None:
    import tempfile

    from app.config import ConfigStore, Settings
    from app.core.workspace import (
        RegistryError,
        Workspace,
        clone_destination,
        clone_url_for,
        default_root,
    )

    # --- settings round-trip
    settings = Settings.from_dict({"local_repos": {"octocat/Hello-World": "C:/work/hello"}})
    check(
        "local_repos survives a settings round-trip",
        settings.local_repos == {"octocat/Hello-World": "C:/work/hello"},
        str(settings.local_repos),
    )
    check(
        "local_repos is empty by default",
        Settings().local_repos == {},
        str(Settings().local_repos),
    )
    check(
        "a malformed local_repos is dropped rather than raising",
        Settings.from_dict({"local_repos": "not a dict"}).local_repos == {},
    )

    # --- destination
    destination = clone_destination("octocat/Hello-World", Path("C:/base"))
    check(
        "the clone destination is <root>/<owner>/<name>",
        destination == Path("C:/base") / "octocat" / "Hello-World",
        str(destination),
    )
    check("the default root sits under the data folder", str(default_root()).endswith("repos"))

    # --- traversal
    for hostile in [
        "../../etc/passwd",
        "owner/../../escape",
        "owner/..",
        "../owner/name",
        "owner/name/../../../x",
        "owner/",
        "/absolute",
    ]:
        try:
            clone_destination(hostile, Path("C:/base"))
        except (RegistryError, ValueError):
            check(f"a hostile name is refused: {hostile!r}", True)
        else:
            check(f"a hostile name is refused: {hostile!r}", False, "it produced a path")

    # --- clone url
    check(
        "an API clone_url is used when present",
        clone_url_for("https://github.com/o/r.git", "o/r") == "https://github.com/o/r.git",
    )
    check(
        "a missing clone_url falls back to github.com",
        clone_url_for("", "o/r") == "https://github.com/o/r.git",
        clone_url_for("", "o/r"),
    )

    # --- registry
    with tempfile.TemporaryDirectory() as tmp:
        store = ConfigStore()
        store.path = Path(tmp) / "settings.json"
        store.settings = Settings()
        registry = Workspace(store)

        repo = Path(tmp) / "clone"
        repo.mkdir()
        check("nothing is registered to begin with", registry.path_for("o/r") is None)

        attached = registry.attach("o/r", repo)
        check("attach records the path", registry.path_for("o/r") == attached, str(attached))
        check("attach persists to the settings file", store.path.exists())
        check(
            "the saved file contains the entry",
            "o/r" in store.path.read_text(encoding="utf-8"),
            store.path.read_text(encoding="utf-8")[:120],
        )

        # A second store reading the same file must see it: that is the whole
        # point of writing to disk rather than keeping it in memory.
        reloaded = ConfigStore()
        reloaded.path = store.path
        reloaded.load()
        check(
            "a store reloaded from the file sees the entry",
            Workspace(reloaded).path_for("o/r") == attached,
            str(Workspace(reloaded).path_for("o/r")),
        )

        try:
            registry.attach("o/r2", Path(tmp) / "does-not-exist")
        except RegistryError:
            check("attaching a folder that does not exist is refused", True)
        else:
            check("attaching a folder that does not exist is refused", False)

        registry.detach("o/r")
        check("detach forgets the path", registry.path_for("o/r") is None)
        check("detach of an unknown repository is harmless", registry.detach("nobody/nothing") is None)
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -X utf8 tests/git_test.py`
Expected: `ModuleNotFoundError: No module named 'app.core.workspace'`

- [ ] **Step 3: Add the settings field**

In `app/config.py`, inside `Settings`, after `last_repo`:

```python
    #: Local clones, keyed by "owner/name" and holding an absolute path. One
    #: entry per repository, whether it was cloned here or attached, because
    #: downstream there is no difference between the two.
    local_repos: dict[str, str] = field(default_factory=dict)
```

In `Settings.from_dict`, add a branch before the `elif key in bools` chain:

```python
                if key == "local_repos":
                    if not isinstance(value, dict):
                        continue
                    value = {
                        str(name): str(path)
                        for name, path in value.items()
                        if name and path
                    }
                elif key == "readme_sections":
```

Remove the now-duplicated `if key == "readme_sections":` line that followed, and make the chain read `elif key == "readme_sections":`, `elif key in bools:` and so on.

- [ ] **Step 4: Write the registry**

Create `app/core/workspace.py`:

```python
"""Where each repository lives on this machine.

One working tree per repository, and this module is the only place that knows
where it is. A repository arrives in the registry in one of two ways - it was
cloned into the application's own folder, or the user pointed at a clone they
already had - and nothing downstream needs to know which, because both become
the same entry.
"""

from __future__ import annotations

from pathlib import Path

from ..config import ConfigStore, data_dir

#: The characters GitHub allows in an owner or repository name. A name that
#: contains anything else is refused rather than escaped: a repository name is
#: a folder name here, and a name that can climb out of the folder it is meant
#: to sit in must never become a path.
_ALLOWED = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._"
)


class RegistryError(ValueError):
    """A repository name or folder that cannot be registered."""


def _segment(value: str) -> str:
    if not value or value in {".", ".."}:
        raise RegistryError(f"{value!r} is not a usable folder name")
    if any(character not in _ALLOWED for character in value):
        raise RegistryError(f"{value!r} is not a usable folder name")
    return value


def default_root() -> Path:
    """Where a clone goes when the user has not chosen somewhere else."""
    return data_dir() / "repos"


def clone_destination(full_name: str, root: Path | None = None) -> Path:
    """The folder a repository called ``owner/name`` is cloned into."""
    owner, _, name = full_name.partition("/")
    base = Path(root) if root is not None else default_root()
    return base / _segment(owner) / _segment(name)


def clone_url_for(clone_url: str, full_name: str) -> str:
    """The address to clone from.

    The API's own ``clone_url`` is preferred because it is right for a GitHub
    Enterprise host as well; the public address is only a fallback for a
    response that did not carry one.
    """
    url = (clone_url or "").strip()
    if url:
        return url
    return f"https://github.com/{full_name}.git"


class Workspace:
    """The registry of local working trees, persisted in ``settings.json``."""

    def __init__(self, config: ConfigStore) -> None:
        self.config = config

    def all(self) -> dict[str, str]:
        return dict(self.config.settings.local_repos or {})

    def path_for(self, full_name: str) -> Path | None:
        raw = (self.config.settings.local_repos or {}).get(full_name)
        return Path(raw) if raw else None

    def is_registered(self, full_name: str) -> bool:
        return bool((self.config.settings.local_repos or {}).get(full_name))

    def attach(self, full_name: str, path: str | Path) -> Path:
        resolved = Path(path).expanduser().resolve()
        if not resolved.is_dir():
            raise RegistryError(f"{resolved} is not a folder")
        entries = dict(self.config.settings.local_repos or {})
        entries[full_name] = str(resolved)
        self.config.save(local_repos=entries)
        return resolved

    def detach(self, full_name: str) -> None:
        entries = dict(self.config.settings.local_repos or {})
        if entries.pop(full_name, None) is None:
            return
        self.config.save(local_repos=entries)
```

- [ ] **Step 5: Register the suite**

In `tests/run_all_tests.py`, add `"git_test.py",` to `SUITES` after `"repo_admin_test.py",`.

Then add the entry point at the end of `tests/git_test.py`:

```python
def main() -> int:
    test_workspace()

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        for name in FAILED:
            print("  failed:", name)
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 6: Run the suite**

Run: `python -X utf8 tests/git_test.py`
Expected: every check passes, `0 failed`.

- [ ] **Step 7: Commit**

```bash
git add app/config.py app/core/workspace.py tests/git_test.py tests/run_all_tests.py
git commit -m "Add the local workspace registry

One entry per repository in settings.json, keyed by owner/name. Cloning and
attaching are the same write, so nothing downstream has to care which
happened.

A repository name becomes a folder name, so it is validated against the
character set GitHub allows rather than escaped: a name containing .. must not
be able to produce a path outside the clones folder."
```

---

### Task 2: The git executable and structured errors

**Files:**
- Create: `app/core/git.py`
- Modify: `tests/git_test.py`

**Interfaces:**
- Consumes: nothing
- Produces:
  - `git.TOKEN_ENV: str`, `git.CREDENTIAL_HELPER: str`
  - `git.GitNotFound(RuntimeError)`, `git.GitError(RuntimeError)` with `.command`, `.returncode`, `.stderr`
  - `git.Git(executable="")` with `.available`, `.version()`, `.locate()`, `.run(args, cwd=None, *, token="", timeout=120) -> str`

- [ ] **Step 1: Write the failing test**

Append to `tests/git_test.py`:

```python
def test_git_service() -> None:
    import subprocess

    from app.core.git import Git, GitError, GitNotFound

    git = Git.locate()
    check("git is found on PATH", git is not None)
    if git is None:
        return

    check("a located git reports a path", Path(git.executable).exists(), git.executable)
    check("git reports its version", git.version().startswith("git version"), git.version())

    # --- a missing executable is its own error, not a generic failure
    absent = Git("")
    check("an empty executable is not available", not absent.available)
    try:
        absent.run(["--version"])
    except GitNotFound:
        check("running without git raises GitNotFound", True)
    else:
        check("running without git raises GitNotFound", False)

    # --- a failure carries git's own words
    try:
        git.run(["rev-parse", "--show-toplevel"], cwd=Path(tempfile.gettempdir()))
    except GitError as exc:
        check("a failing command raises GitError", True)
        check("the error carries a return code", exc.returncode not in (None, 0), str(exc.returncode))
        check("the error carries git's stderr", "not a git repository" in str(exc), str(exc))
    else:
        check("a failing command raises GitError", False)

    # --- the environment is scrubbed of the variables that redirect git
    captured: dict[str, object] = {}
    real_run = subprocess.run

    def spy(command, **kwargs):
        captured["command"] = list(command)
        captured["env"] = dict(kwargs.get("env") or {})
        return real_run(command, **kwargs)

    import app.core.git as git_module

    git_module.subprocess.run = spy
    try:
        git.run(["--version"], token="ghp_TESTTOKEN")
    finally:
        git_module.subprocess.run = real_run

    env = captured["env"]
    command = captured["command"]
    check("the token is not in the command arguments", "ghp_TESTTOKEN" not in " ".join(command), str(command))
    check("the helper names the variable, not the value", "$GHM_GIT_TOKEN" in " ".join(command))
    check("the token is in the child environment", env.get("GHM_GIT_TOKEN") == "ghp_TESTTOKEN")
    check("terminal prompts are disabled", env.get("GIT_TERMINAL_PROMPT") == "0")

    os.environ["GIT_DIR"] = "C:/somewhere/else/.git"
    try:
        git_module.subprocess.run = spy
        try:
            git.run(["--version"])
        finally:
            git_module.subprocess.run = real_run
    finally:
        os.environ.pop("GIT_DIR", None)
    check("an inherited GIT_DIR is removed", "GIT_DIR" not in captured["env"])
```

Add `import tempfile` to the module's imports at the top of the file.

- [ ] **Step 2: Run it to verify it fails**

Run: `python -X utf8 tests/git_test.py`
Expected: `ModuleNotFoundError: No module named 'app.core.git'`

- [ ] **Step 3: Write the service**

Create `app/core/git.py` with the data types and the runner:

```python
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

#: The variable the credential helper reads. Set on the child only.
TOKEN_ENV = "GHM_GIT_TOKEN"

#: ``$1`` is the action git passes a helper, not the prompt, so this declares
#: both fields instead of branching on what was asked for.
CREDENTIAL_HELPER = (
    "!f() { echo username=x-access-token; echo password=$GHM_GIT_TOKEN; }; f"
)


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


class Git:
    """A git executable on this machine."""

    def __init__(self, executable: str = "") -> None:
        self.executable = executable or shutil.which("git") or ""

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
```

- [ ] **Step 4: Run the suite**

Run: `python -X utf8 tests/git_test.py`
Expected: all checks pass.

- [ ] **Step 5: Commit**

```bash
git add app/core/git.py tests/git_test.py
git commit -m "Run the git on this machine, with the token out of the arguments

GIT_TERMINAL_PROMPT=0 because the app has no terminal to answer a prompt,
CREATE_NO_WINDOW so a windowed build does not flash a console, and GIT_DIR /
GIT_WORK_TREE / GIT_INDEX_FILE removed so a shell that exported one cannot
point every command at a different repository.

The token is set on the child's environment and referred to by name in the
credential helper. An argument is readable by every process on the machine; an
environment variable is not."
```

---

### Task 3: Reading status

**Files:**
- Modify: `app/core/git.py`
- Modify: `tests/git_test.py`

**Interfaces:**
- Consumes: `Git`, `GitError`, `GitStatus`, `FileChange`
- Produces:
  - `git.parse_status(raw: str) -> GitStatus`
  - `git.GitRepo(path, git=None, *, token="")` with `.path`, `.git`, `.token`, `.is_repo() -> bool`, `.status() -> GitStatus`

- [ ] **Step 1: Write the failing test**

Append to `tests/git_test.py`:

```python
def _make_repo(root: Path) -> None:
    """A repository with one commit, built with the real git."""
    import subprocess

    env = dict(os.environ)
    env.update(
        {
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
        }
    )
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    (root / "b.txt").write_text("two\n", encoding="utf-8")
    (root / "c.txt").write_text("three\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(root), env=env, check=True)
    subprocess.run(["git", "add", "."], cwd=str(root), env=env, check=True)
    subprocess.run(
        ["git", "commit", "-q", "-m", "first commit"], cwd=str(root), env=env, check=True
    )


def test_status() -> None:
    import tempfile

    from app.core.git import Git, GitRepo, parse_status

    git = Git.locate()
    if git is None:
        return

    with tempfile.TemporaryDirectory() as tmp:
        # A path with a space and a non-ASCII character: the application's data
        # folder can contain one, and git on Windows has historically been
        # uneven about them.
        root = Path(tmp) / "probe repo" / "café"
        root.mkdir(parents=True)
        _make_repo(root)

        repo = GitRepo(root, git)
        check("a real repository is recognised", repo.is_repo())
        check(
            "a folder that is not a repository is not recognised",
            not GitRepo(Path(tmp), git).is_repo(),
        )
        # --show-toplevel answers from a subfolder too, so a subfolder attached
        # by mistake must not be reported as a working tree of its own.
        (root / "sub").mkdir(exist_ok=True)
        check(
            "a subfolder of a repository is not mistaken for its root",
            not GitRepo(root / "sub", git).is_repo(),
        )

        status = repo.status()
        check("a clean tree reports clean", status.clean, str(status))
        check("the branch is read", status.branch == "main", status.branch)
        check("a branch with no upstream is empty", status.upstream == "", status.upstream)
        check("a branch with no upstream is not detached", not status.detached)

        (root / "a.txt").write_text("changed\n", encoding="utf-8")
        (root / "b.txt").write_text("changed\n", encoding="utf-8")
        import subprocess

        subprocess.run(["git", "add", "b.txt"], cwd=str(root), check=True)
        (root / "new file with space.txt").write_text("x\n", encoding="utf-8")
        subprocess.run(["git", "mv", "c.txt", "c renamed.txt"], cwd=str(root), check=True)

        status = repo.status()
        check("an unstaged change is listed", [c.path for c in status.unstaged] == ["a.txt"],
              str([c.path for c in status.unstaged]))
        check("a staged change is listed", [c.path for c in status.staged] == ["b.txt", "c renamed.txt"],
              str([c.path for c in status.staged]))
        check("a staged change is marked staged", all(c.staged for c in status.staged))
        check("a rename keeps its new path", any(c.path == "c renamed.txt" for c in status.staged),
              str([c.path for c in status.staged]))
        check(
            "a path with a space survives intact",
            [c.path for c in status.untracked] == ["new file with space.txt"],
            str([c.path for c in status.untracked]),
        )
        check("an unstaged change is not marked staged", all(not c.staged for c in status.unstaged))
        check("the tree is no longer clean", not status.clean)
        check("the change count covers every group", len(status.changes) == 4, str(status.changes))

    # --- the parser alone, on output git actually produced
    raw = (
        "# branch.oid cf2c97284b799ac34ed66a3a35040f6e1138d921\0"
        "# branch.head main\0"
        "# branch.upstream origin/main\0"
        "# branch.ab +2 -1\0"
        "1 .M N... 100644 100644 100644 5626abf0 5626abf0 a.txt\0"
        "1 M. N... 100644 100644 100644 f719efd4 6bff0eb5 b.txt\0"
        "2 R. N... 100644 100644 100644 2bdf67ab 2bdf67ab R100 c renamed.txt\0c.txt\0"
        "u UU N... 100644 100644 100644 100644 aaa bbb ccc conflict.txt\0"
        "? new file with space.txt\0"
    )
    status = parse_status(raw)
    check("ahead and behind are parsed", (status.ahead, status.behind) == (2, 1),
          f"{status.ahead}/{status.behind}")
    check("the upstream is parsed", status.upstream == "origin/main", status.upstream)
    check("a rename consumes its original path", [c.path for c in status.staged] == ["b.txt", "c renamed.txt"],
          str([c.path for c in status.staged]))
    check("the untracked path after a rename is not eaten",
          [c.path for c in status.untracked] == ["new file with space.txt"],
          str([c.path for c in status.untracked]))
    check("a conflict is its own group", [c.path for c in status.conflicted] == ["conflict.txt"],
          str([c.path for c in status.conflicted]))

    detached = parse_status("# branch.oid abc\0# branch.head (detached)\0")
    check("a detached HEAD is recognised", detached.detached)
    check("a detached HEAD has no branch name", detached.branch == "", detached.branch)
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -X utf8 tests/git_test.py`
Expected: `ImportError: cannot import name 'parse_status'`.

- [ ] **Step 3: Write the parser and `GitRepo`**

Append to `app/core/git.py`:

```python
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
```

- [ ] **Step 4: Run the suite**

Run: `python -X utf8 tests/git_test.py`
Expected: all checks pass.

- [ ] **Step 5: Commit**

```bash
git add app/core/git.py tests/git_test.py
git commit -m "Read a working tree's status

--porcelain=v2 --branch -z, because -z leaves paths unquoted and v2 carries
the branch, the upstream and the ahead/behind counts in one call.

The rename record is why the parser is a while loop: git emits the new path
in the record and the original path as the next NUL-terminated record, so a
plain split loses whichever file follows it."
```

---

### Task 4: Reading the log

**Files:**
- Modify: `app/core/git.py`
- Modify: `tests/git_test.py`

**Interfaces:**
- Consumes: `Commit`, `GitError`
- Produces: `git.parse_log(raw: str) -> list[Commit]`, `GitRepo.log(limit=50) -> list[Commit]`, `GitRepo.remotes() -> dict[str, str]`, `GitRepo.upstream() -> str`

- [ ] **Step 1: Write the failing test**

```python
def test_log() -> None:
    import tempfile

    from app.core.git import Git, GitRepo, parse_log

    git = Git.locate()
    if git is None:
        return

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "log"
        root.mkdir()
        _make_repo(root)
        repo = GitRepo(root, git)

        commits = repo.log(10)
        check("the log returns the commit", len(commits) == 1, str(commits))
        check("a commit carries a full sha", len(commits[0].sha) == 40, commits[0].sha)
        check("a commit carries a short sha", len(commits[0].short) == 7, commits[0].short)
        check("a commit carries its subject", commits[0].subject == "first commit", commits[0].subject)
        check("a commit carries its author", commits[0].author == "Test", commits[0].author)
        check("a commit carries a date", "T" in commits[0].date, commits[0].date)

        (root / "d.txt").write_text("four\n", encoding="utf-8")
        import subprocess

        env = dict(os.environ)
        env.update(
            {
                "GIT_AUTHOR_NAME": "Test",
                "GIT_AUTHOR_EMAIL": "test@example.invalid",
                "GIT_COMMITTER_NAME": "Test",
                "GIT_COMMITTER_EMAIL": "test@example.invalid",
            }
        )
        subprocess.run(["git", "add", "."], cwd=str(root), env=env, check=True)
        subprocess.run(
            ["git", "commit", "-q", "-m", "second\n\nwith a body"], cwd=str(root), env=env, check=True
        )
        commits = repo.log(10)
        check("newest comes first", commits[0].subject == "second", commits[0].subject)
        check("a body does not become the subject", "\n" not in commits[0].subject, commits[0].subject)
        check("the limit is honoured", len(repo.log(1)) == 1, str(len(repo.log(1))))

        # --- unborn HEAD is an empty history, not a failure
        empty = Path(tmp) / "empty"
        empty.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(empty), check=True)
        check("a repository with no commits has an empty log", GitRepo(empty, git).log(10) == [])

        check("a repository with no remote has no remotes", repo.remotes() == {}, str(repo.remotes()))
        check("a repository with no upstream reports none", repo.upstream() == "", repo.upstream())

    parsed = parse_log(
        "abc123\x1fAda\x1f2026-01-01T00:00:00+00:00\x1fFirst\x1e"
        "def456\x1fAda\x1f2026-01-02T00:00:00+00:00\x1fSecond\x1e"
    )
    check("the log parser reads two commits", len(parsed) == 2, str(len(parsed)))
    check("the log parser keeps order", [c.sha for c in parsed] == ["abc123", "def456"],
          str([c.sha for c in parsed]))
    check("an empty log parses to nothing", parse_log("") == [])
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -X utf8 tests/git_test.py`
Expected: `ImportError: cannot import name 'parse_log'`.

- [ ] **Step 3: Write it**

Append to `app/core/git.py`:

```python
#: Records separated by 0x1e and fields by 0x1f. A commit subject can contain
#: a newline, so a line-based format would let one commit's subject be read as
#: the start of the next commit.
_LOG_FORMAT = "--pretty=format:%H%x1f%an%x1f%aI%x1f%s%x1e"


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


class GitRepo:
    # ... (the class from Task 3 continues with these methods)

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
```

- [ ] **Step 4: Run the suite**

Run: `python -X utf8 tests/git_test.py`
Expected: all checks pass.

- [ ] **Step 5: Commit**

```bash
git add app/core/git.py tests/git_test.py
git commit -m "Read the commit log

Fields separated by 0x1f and records by 0x1e, so a subject containing a
newline cannot be mistaken for the start of the next commit.

A branch with no commits yet is reported by git as an error. That is an empty
history, not a failure, and the two are told apart by git's own words rather
than by swallowing every error."
```

---

### Task 5: Pull and push

**Files:**
- Modify: `app/core/git.py`
- Modify: `tests/git_test.py`

**Interfaces:**
- Consumes: `GitStatus`, `NoUpstream`
- Produces: `GitRepo.pull() -> str`, `GitRepo.push() -> str`

- [ ] **Step 1: Write the failing test**

```python
def test_sync() -> None:
    """Pull and push against a bare repository on local disk - no network."""
    import subprocess
    import tempfile

    from app.core.git import Git, GitRepo, NoUpstream

    git = Git.locate()
    if git is None:
        return

    env = dict(os.environ)
    env.update(
        {
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
        }
    )

    with tempfile.TemporaryDirectory() as tmp:
        remote = Path(tmp) / "remote.git"
        subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)

        root = Path(tmp) / "work"
        root.mkdir()
        _make_repo(root)
        repo = GitRepo(root, git)
        subprocess.run(
            ["git", "remote", "add", "origin", str(remote)], cwd=str(root), check=True
        )

        # --- first push sets the upstream
        check("a branch starts with no upstream", repo.status().upstream == "")
        try:
            repo.pull()
        except NoUpstream:
            check("pulling with no upstream says so", True)
        else:
            check("pulling with no upstream says so", False)

        repo.push()
        check("the first push sets an upstream", repo.status().upstream == "origin/main",
              repo.status().upstream)
        check("the remote received the branch",
              "main" in subprocess.run(
                  ["git", "branch", "--list"], cwd=str(remote), capture_output=True,
                  text=True, check=True,
              ).stdout)

        # --- a local commit makes the branch ahead
        (root / "e.txt").write_text("five\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(root), env=env, check=True)
        subprocess.run(
            ["git", "commit", "-q", "-m", "local work"], cwd=str(root), env=env, check=True
        )
        check("a local commit shows as ahead", repo.status().ahead == 1, str(repo.status().ahead))

        repo.push()
        check("pushing clears the ahead count", repo.status().ahead == 0, str(repo.status().ahead))

        # --- a second clone pulls the commit
        other = Path(tmp) / "other"
        subprocess.run(["git", "clone", "-q", str(remote), str(other)], check=True)
        subprocess.run(["git", "config", "user.email", "t@example.invalid"], cwd=str(other), check=True)
        subprocess.run(["git", "config", "user.name", "T"], cwd=str(other), check=True)
        (other / "e.txt").write_text("six\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(other), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "from elsewhere"], cwd=str(other), check=True)
        subprocess.run(["git", "push", "-q"], cwd=str(other), check=True)

        subprocess.run(["git", "fetch", "-q"], cwd=str(root), check=True)
        check("a remote commit shows as behind", repo.status().behind == 1,
              str(repo.status().behind))

        output = repo.pull()
        check("pulling a fast-forward succeeds", isinstance(output, str))
        check("the pulled file arrived", (root / "e.txt").read_text(encoding="utf-8") == "six\n",
              (root / "e.txt").read_text(encoding="utf-8"))
        check("pulling clears the behind count", repo.status().behind == 0,
              str(repo.status().behind))

        # --- pull refuses to invent a merge commit
        (root / "f.txt").write_text("local\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(root), env=env, check=True)
        subprocess.run(
            ["git", "commit", "-q", "-m", "diverging local"], cwd=str(root), env=env, check=True
        )
        (other / "f.txt").write_text("remote\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(other), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "diverging remote"], cwd=str(other), check=True)
        subprocess.run(["git", "push", "-q"], cwd=str(other), check=True)
        subprocess.run(["git", "fetch", "-q"], cwd=str(root), check=True)
        before = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(root), capture_output=True, text=True, check=True
        ).stdout.strip()
        try:
            repo.pull()
        except Exception as exc:
            check("a diverged pull is refused", True)
            check("the refusal is git's own message",
                  "fast-forward" in str(exc).lower() or "diverg" in str(exc).lower(), str(exc)[:120])
        else:
            check("a diverged pull is refused", False)
        after = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(root), capture_output=True, text=True, check=True
        ).stdout.strip()
        check("a refused pull leaves HEAD alone", before == after, f"{before[:7]} -> {after[:7]}")

        # --- detached HEAD is refused with a sentence, not a git dump
        subprocess.run(["git", "checkout", "-q", "--detach", "HEAD"], cwd=str(root), check=True)
        detached = GitRepo(root, git)
        check("a detached HEAD is reported as detached", detached.status().detached)
        try:
            detached.push()
        except Exception as exc:
            check("pushing from a detached HEAD is refused", "detached" in str(exc).lower(), str(exc)[:120])
        else:
            check("pushing from a detached HEAD is refused", False)
        try:
            detached.pull()
        except Exception as exc:
            check("pulling into a detached HEAD is refused", "detached" in str(exc).lower(), str(exc)[:120])
        else:
            check("pulling into a detached HEAD is refused", False)
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -X utf8 tests/git_test.py`
Expected: `AttributeError: 'GitRepo' object has no attribute 'pull'`.

- [ ] **Step 3: Write it**

Add to `GitRepo` in `app/core/git.py`:

```python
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
        return self.git.run(
            args, cwd=self.path, token=self.token, timeout=600
        )
```

- [ ] **Step 4: Run the suite**

Run: `python -X utf8 tests/git_test.py`
Expected: all checks pass. If the diverged-pull check fails, read git's message and widen the match to the text git actually prints; do not relax the assertion to `True`.

- [ ] **Step 5: Commit**

```bash
git add app/core/git.py tests/git_test.py
git commit -m "Sync a working tree: pull fast-forward only, push with an upstream

Pull is --ff-only --no-rebase so a merge commit is never created behind the
user's back and a diverged branch is reported instead of merged.

Push uses the branch's own upstream when there is one and sets it on the first
push, so the second push needs no arguments.

Both refuse a detached HEAD with a sentence, because the git error for that
case describes a state the user may not know they are in."
```

---

### Task 6: Cloning, with the source checked

**Files:**
- Modify: `app/core/git.py`
- Modify: `tests/git_test.py`

**Interfaces:**
- Consumes: `Git`, `GitError`
- Produces: `git.check_clone_source(source: str) -> str`, `GitRepo.clone(source, destination, *, git=None, token="", timeout=1800) -> GitRepo`

- [ ] **Step 1: Write the failing test**

```python
def test_clone() -> None:
    import subprocess
    import tempfile

    from app.core.git import Git, GitError, GitRepo, check_clone_source

    # --- a source that can run something, or read the disk, is refused
    for hostile in [
        "ext::sh -c touch% /tmp/pwned",
        "ext::git-upload-pack /tmp/x",
        "file:///C:/Windows/win.ini",
        "ssh://git@github.com/o/r.git",
        "ftp://example.invalid/r.git",
    ]:
        try:
            check_clone_source(hostile)
        except GitError:
            check(f"a hostile clone source is refused: {hostile.split(':', 1)[0]}://", True)
        else:
            check(f"a hostile clone source is refused: {hostile.split(':', 1)[0]}://", False)

    check(
        "an https source is allowed",
        check_clone_source("https://github.com/o/r.git") == "https://github.com/o/r.git",
    )
    check(
        "a local folder is allowed",
        check_clone_source("C:/work/repo") == "C:/work/repo",
        check_clone_source("C:/work/repo"),
    )

    git = Git.locate()
    if git is None:
        return

    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "source"
        source.mkdir()
        _make_repo(source)
        target = Path(tmp) / "clones" / "o" / "r"
        cloned = GitRepo.clone(str(source), target, git=git)
        check("clone creates the folder", target.is_dir())
        check("clone checked out the files", (target / "a.txt").is_file())
        check("clone returns a repository at the destination",
              cloned.is_repo() and cloned.path == target)
        check("clone did not create a remote with a token in it",
              "ghp_" not in (target / ".git" / "config").read_text(encoding="utf-8"))
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -X utf8 tests/git_test.py`
Expected: `ImportError: cannot import name 'check_clone_source'`.

- [ ] **Step 3: Write it**

Add to `app/core/git.py` (the import of `urlsplit` goes with the other imports, and the function above `GitRepo`):

```python
from urllib.parse import urlsplit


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
```

Add to `GitRepo`:

```python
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
```

- [ ] **Step 4: Run the suite**

Run: `python -X utf8 tests/git_test.py`
Expected: all checks pass.

- [ ] **Step 5: Commit**

```bash
git add app/core/git.py tests/git_test.py
git commit -m "Clone only from https or a local folder

git treats a URL as a transport, and ext:: runs an arbitrary command. The
source is refused by scheme rather than by listing the dangerous ones, so a
transport nobody thought of is refused too.

Clones are full: a depth-1 clone cannot be pushed safely and its history is
truncated."
```

---

### Task 7: Prove the credential on the wire

**Files:**
- Modify: `tests/git_test.py`

**Interfaces:**
- Consumes: `Git.run(..., token=...)`, `TOKEN_ENV`, `CREDENTIAL_HELPER`
- Produces: nothing new; this task asserts the behaviour the design claims.

- [ ] **Step 1: Write the test**

```python
def test_authentication() -> None:
    """The pair that reaches the server is x-access-token:<the token>.

    A local server stands in for GitHub: it demands basic authentication and
    records what it was sent. Asserting against a real host would only prove
    that a wrong credential was rejected, which is not the same claim.
    """
    import base64
    import tempfile
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from app.core.git import TOKEN_ENV, Git

    token = "ghp_WIRE0123456789"
    seen: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            header = self.headers.get("Authorization", "")
            if header.startswith("Basic "):
                decoded = base64.b64decode(header[6:]).decode("utf-8", "replace")
                seen["user"], _, seen["password"] = decoded.partition(":")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(b"ok\n")
                return
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="git"')
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/repo.git"

    git = Git.locate()
    if git is None:
        server.shutdown()
        return

    captured: dict[str, object] = {}
    import subprocess

    import app.core.git as git_module

    real_run = subprocess.run

    def spy(command, **kwargs):
        captured["command"] = list(command)
        captured["env"] = dict(kwargs.get("env") or {})
        return real_run(command, **kwargs)

    try:
        git_module.subprocess.run = spy
        try:
            git.run(["ls-remote", url], token=token, timeout=90)
        except Exception:
            # The fake server speaks HTTP, not the git protocol, so the command
            # fails after authenticating. Reaching that point is the proof.
            pass
        finally:
            git_module.subprocess.run = real_run
    finally:
        server.shutdown()

    check("the server received a credential", "user" in seen)
    check("the username is x-access-token, not the token", seen.get("user") == "x-access-token",
          str(seen.get("user")))
    check("the password is the token", seen.get("password") == token, "mismatch")
    check("the token is absent from the arguments",
          token not in " ".join(captured.get("command", [])), str(captured.get("command"))[:160])
    check("the token travels in the child environment",
          captured.get("env", {}).get(TOKEN_ENV) == token)
```

- [ ] **Step 2: Run it**

Run: `python -X utf8 tests/git_test.py`
Expected: all four authentication checks pass. If "the username is x-access-token" fails, the helper is returning the token for both fields; check that `CREDENTIAL_HELPER` declares `username=x-access-token`.

- [ ] **Step 3: Commit**

```bash
git add tests/git_test.py
git commit -m "Assert the credential that actually goes on the wire

A local server records the Authorization header, so the test proves the pair
is x-access-token:<token> rather than proving that some wrong pair was
rejected by GitHub.

It also asserts the token is in neither the arguments nor .git/config."
```

---

### Task 8: Carry the clone address from the API

**Files:**
- Modify: `app/core/github_api.py:171-230`
- Modify: `tests/git_test.py`

**Interfaces:**
- Consumes: `RepoSummary.from_api`
- Produces: `RepoSummary.clone_url: str`

- [ ] **Step 1: Write the failing test**

```python
def test_repo_summary_clone_url() -> None:
    from app.core.github_api import RepoSummary

    summary = RepoSummary.from_api(
        {
            "full_name": "octocat/Hello-World",
            "clone_url": "https://github.example.com/octocat/Hello-World.git",
            "html_url": "https://github.example.com/octocat/Hello-World",
        }
    )
    check("a repository carries its clone address",
          summary.clone_url == "https://github.example.com/octocat/Hello-World.git",
          summary.clone_url)
    check("a missing clone address is empty, not a guess",
          RepoSummary.from_api({"full_name": "o/r"}).clone_url == "")
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -X utf8 tests/git_test.py`
Expected: `AttributeError: 'RepoSummary' object has no attribute 'clone_url'`.

- [ ] **Step 3: Add the field**

In `app/core/github_api.py`, inside `RepoSummary`, after `html_url: str = ""`:

```python
    #: The address the API says to clone from. Preferred over constructing one,
    #: because it is also right for a GitHub Enterprise host.
    clone_url: str = ""
```

In `from_api`, next to the `html_url=` assignment:

```python
            clone_url=raw.get("clone_url") or "",
```

Add the call `test_repo_summary_clone_url()` to `main()` before the summary print.

- [ ] **Step 4: Run the suite**

Run: `python -X utf8 tests/git_test.py`
Expected: all checks pass.

- [ ] **Step 5: Commit**

```bash
git add app/core/github_api.py tests/git_test.py
git commit -m "Carry the repository's clone address

The API already sends clone_url; reading it is what makes cloning work
against a GitHub Enterprise host without a second code path."
```

---

### Task 9: The Local tab

**Files:**
- Create: `app/ui/pages/repo_local.py`

**Interfaces:**
- Consumes: `Workspace`, `Git`, `GitRepo`, `GitStatus`, `Commit`, `clone_destination`, `clone_url_for`, `workers.run`, `Card`, `button`, `label`, `note`, `confirm`
- Produces:
  - `repo_local.read_state(path, git, token) -> dict[str, Any]`
  - `repo_local.LocalTab(page)` with `.repo`, `.workspace`, `.git`, `.panel`, `.chooser`, `.missing`, `.commits`, `.changes`, `.branch_label`, `.sync_label`, `.clean_label`, `.result`, `.pull_btn`, `.push_btn`, `.clone_btn`, `.attach_btn`, `.detach_btn`, `.set_repo(full_name)`, `.refresh()`, `._render_state(state)`

- [ ] **Step 1: Write the widget**

Create `app/ui/pages/repo_local.py`:

```python
"""The Local tab: what this repository looks like on disk, and how to sync it.

Three states, and the tab shows exactly one of them:

  - git is not installed, so nothing local is possible;
  - no working tree is registered, so the user clones or attaches one;
  - a working tree is registered, so its status, commits and sync buttons.

The reading happens on a worker thread. A git command is fast, but "fast" is
not "instant", and the rule in this application is that the interface never
waits on a process.
"""

from __future__ import annotations

import webbrowser
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...core.git import Git, GitError, GitNotFound, GitRepo, GitStatus
from ...core.workspace import (
    RegistryError,
    Workspace,
    clone_destination,
    clone_url_for,
)
from .. import workers
from ..dialogs import confirm
from ..widgets import Card, button, label, note

#: Git's own download page, offered when git is missing rather than leaving
#: the user to guess what to install.
GIT_DOWNLOAD_URL = "https://git-scm.com/downloads"


def read_state(path: Path, git: Git, token: str) -> dict[str, Any]:
    """Everything the panel needs, read off the worker thread."""
    repository = GitRepo(path, git, token=token)
    if not repository.is_repo():
        return {"kind": "not-a-repo", "path": path}
    try:
        return {
            "kind": "ok",
            "path": path,
            "status": repository.status(),
            "commits": repository.log(50),
        }
    except (GitError, GitNotFound) as exc:
        # GitNotFound is not a GitError: it is the executable disappearing
        # between the tab opening and the read, and it has to reach the panel
        # as a message rather than as a traceback.
        return {"kind": "error", "path": path, "message": str(exc)}


def _table(headers: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().setVisible(False)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    return table


class LocalTab(QWidget):
    """The Local tab inside the Repository page."""

    def __init__(self, page: Any) -> None:
        super().__init__(page)
        self.page = page
        self.ctx = page.ctx
        self.workspace = Workspace(page.ctx.config)
        self.git = Git.locate()
        self.repo = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(12)

        # --- git missing -------------------------------------------------
        self.missing = Card(
            "git is not installed",
            "The local workspace needs git. Nothing else in the app does.",
        )
        self.missing.body.addWidget(
            note(
                "Install git, then reopen this tab. The application looks for it "
                "on PATH and never bundles its own copy, so the git you already "
                "use is the one that runs."
            )
        )
        self.missing.body.addWidget(
            button(
                "How to install git",
                variant="primary",
                icon="external",
                on_click=lambda: webbrowser.open(GIT_DOWNLOAD_URL),
            )
        )
        layout.addWidget(self.missing)

        # --- nothing registered ------------------------------------------
        self.chooser = Card(
            "No local copy",
            "Clone this repository here, or point the app at a clone you already have.",
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        self.clone_btn = button(
            "Clone here", variant="primary", icon="download", on_click=self.clone_here
        )
        self.attach_btn = button(
            "Attach existing folder",
            variant="ghost",
            icon="folder",
            on_click=self.attach_folder,
        )
        row.addWidget(self.clone_btn)
        row.addWidget(self.attach_btn)
        row.addStretch(1)
        self.chooser.body.addLayout(row)
        self.destination = note("", "faint")
        self.chooser.body.addWidget(self.destination)
        layout.addWidget(self.chooser)

        # --- a working tree ----------------------------------------------
        self.panel = QWidget()
        panel = QVBoxLayout(self.panel)
        panel.setContentsMargins(0, 0, 0, 0)
        panel.setSpacing(12)

        self.status_card = Card("Working tree", "")
        self.branch_label = label("", "h3")
        self.sync_label = label("", "dim")
        self.clean_label = label("", "faint")
        self.path_label = label("", "mono")
        self.path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.status_card.body.addWidget(self.branch_label)
        self.status_card.body.addWidget(self.sync_label)
        self.status_card.body.addWidget(self.clean_label)
        self.status_card.body.addWidget(self.path_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.pull_btn = button("Pull", variant="primary", icon="download", on_click=self.pull)
        self.push_btn = button("Push", variant="ghost", icon="upload", on_click=self.push)
        self.detach_btn = button("Detach", variant="ghost", icon="x", on_click=self.detach)
        actions.addWidget(self.pull_btn)
        actions.addWidget(self.push_btn)
        actions.addStretch(1)
        actions.addWidget(self.detach_btn)
        self.status_card.body.addLayout(actions)
        self.result = note("", "faint")
        self.status_card.body.addWidget(self.result)
        panel.addWidget(self.status_card)

        commits_box = Card("Recent commits", "")
        self.commits = _table(["Commit", "Message", "Author"])
        self.commits.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        commits_box.body.addWidget(self.commits)
        panel.addWidget(commits_box, 2)

        changes_box = Card("Changes", "Read-only for now.")
        self.changes = _table(["File", "State", "Where"])
        self.changes.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        changes_box.body.addWidget(self.changes)
        panel.addWidget(changes_box, 1)

        layout.addWidget(self.panel, 1)

        self._show_nothing()

    # ------------------------------------------------------------- lifecycle
    def set_repo(self, full_name: str) -> None:
        self.repo = full_name
        if full_name:
            self.destination.setText(f"A clone would go to {clone_destination(full_name)}")

    def refresh(self) -> None:
        if not self._can_read():
            return
        if self.git is None:
            self._show_missing()
            return
        path = self.workspace.path_for(self.repo)
        if path is None:
            self._show_chooser()
            return

        self._show_panel(path)
        self.page.status.setText("Reading the working tree…")
        workers.run(
            f"local-read:{self.repo}",
            lambda: read_state(path, self.git, self.ctx.token),
            on_result=self._render_state,
            on_error=lambda message: self.result.setText(message),
            on_finish=lambda: self.page.status.setText(""),
        )

    def _can_read(self) -> bool:
        if not self.repo:
            self._show_nothing()
            return False
        return True

    def _show_nothing(self) -> None:
        self.missing.hide()
        self.chooser.hide()
        self.panel.hide()

    def _show_missing(self) -> None:
        self.missing.show()
        self.chooser.hide()
        self.panel.hide()

    def _show_chooser(self) -> None:
        self.missing.hide()
        self.chooser.show()
        self.panel.hide()

    def _show_panel(self, path: Path) -> None:
        self.missing.hide()
        self.chooser.hide()
        self.panel.show()
        self.path_label.setText(str(path))

    # -------------------------------------------------------------- rendering
    def _render_state(self, state: dict[str, Any]) -> None:
        kind = state.get("kind")
        path = state.get("path")
        if kind == "not-a-repo":
            self._show_chooser()
            self.page.notify("That folder is no longer a git repository.", "warning")
            self.workspace.detach(self.repo)
            return
        if kind == "error":
            self._show_panel(path)
            self.result.setText(state.get("message", ""))
            return

        self._show_panel(path)
        self.result.setText("")
        status: GitStatus = state["status"]

        if status.detached:
            branch = "detached HEAD"
        elif status.branch:
            branch = status.branch
        else:
            branch = "(no branch)"
        upstream = status.upstream or "no upstream"
        self.branch_label.setText(f"{branch}  →  {upstream}")

        parts: list[str] = []
        if status.ahead:
            parts.append(f"{status.ahead} ahead")
        if status.behind:
            parts.append(f"{status.behind} behind")
        self.sync_label.setText(", ".join(parts) if parts else "Up to date")

        if status.clean:
            self.clean_label.setText("Working tree clean")
        else:
            self.clean_label.setText(f"{len(status.changes)} change(s)")

        commits = state.get("commits") or []
        self.commits.setRowCount(len(commits))
        for row, commit in enumerate(commits):
            self.commits.setItem(row, 0, QTableWidgetItem(commit.short))
            self.commits.setItem(row, 1, QTableWidgetItem(commit.subject))
            self.commits.setItem(row, 2, QTableWidgetItem(commit.author))

        changes = status.changes
        self.changes.setRowCount(len(changes))
        for row, change in enumerate(changes):
            if change.status == "U":
                where = "conflict"
            elif change.status == "?":
                where = "untracked"
            elif change.staged:
                where = "staged"
            else:
                where = "unstaged"
            self.changes.setItem(row, 0, QTableWidgetItem(change.path))
            self.changes.setItem(row, 1, QTableWidgetItem(change.status))
            self.changes.setItem(row, 2, QTableWidgetItem(where))

    # ---------------------------------------------------------------- actions
    def _busy(self, active: bool, text: str = "") -> None:
        for widget in (
            self.clone_btn,
            self.attach_btn,
            self.pull_btn,
            self.push_btn,
            self.detach_btn,
        ):
            widget.setEnabled(not active)
        # Clearing on the way out matters: a finished clone must not leave
        # "Cloning into …" sitting in the page's status line for ever.
        self.page.status.setText(text if active else "")

    def clone_here(self) -> None:
        if not self.repo or self.git is None:
            return
        destination = clone_destination(self.repo)
        if destination.exists() and any(destination.iterdir()):
            self.page.notify(
                f"{destination} already exists and is not empty. Attach it instead, "
                "or move it out of the way.",
                "warning",
            )
            return

        def task() -> str:
            summary = self.ctx.github.get_repo(self.repo)
            url = clone_url_for(getattr(summary, "clone_url", ""), self.repo)
            GitRepo.clone(url, destination, git=self.git, token=self.ctx.token)
            return str(destination)

        self._busy(True, f"Cloning into {destination}…")
        workers.run(
            f"local-clone:{self.repo}",
            task,
            on_result=self._cloned,
            on_error=lambda message: self._failed(message),
            on_finish=lambda: self._busy(False),
        )

    def _cloned(self, path: str) -> None:
        try:
            self.workspace.attach(self.repo, path)
        except RegistryError as exc:
            self.page.notify(str(exc), "error")
            return
        self.page.notify("Cloned.", "success")
        self.refresh()

    def attach_folder(self) -> None:
        if not self.repo or self.git is None:
            return
        chosen = QFileDialog.getExistingDirectory(
            self, "Choose the clone", str(Path.home())
        )
        if not chosen:
            return
        path = Path(chosen)
        if not GitRepo(path, self.git).is_repo():
            self.page.notify("That folder is not a git repository.", "warning")
            return
        try:
            self.workspace.attach(self.repo, path)
        except RegistryError as exc:
            self.page.notify(str(exc), "error")
            return
        self.page.notify("Attached.", "success")
        self.refresh()

    def pull(self) -> None:
        self._run("pull", "Pulling…", lambda repo: repo.pull(), "Pulled.")

    def push(self) -> None:
        self._run("push", "Pushing…", lambda repo: repo.push(), "Pushed.")

    def _run(self, name: str, busy: str, work: Any, done: str) -> None:
        path = self.workspace.path_for(self.repo)
        if path is None or self.git is None:
            return

        def task() -> str:
            return work(GitRepo(path, self.git, token=self.ctx.token))

        self._busy(True, busy)
        workers.run(
            f"local-{name}:{self.repo}",
            task,
            on_result=lambda output: self._finished(done, output),
            on_error=self._failed,
            on_finish=lambda: self._busy(False),
        )

    def _finished(self, headline: str, output: str) -> None:
        detail = (output or "").strip()
        self.result.setText(detail if detail else headline)
        self.page.notify(headline, "success")
        self.refresh()

    def _failed(self, message: str) -> None:
        self.result.setText(message)
        self.page.notify(message, "error")

    def detach(self) -> None:
        if not self.repo:
            return
        if not confirm(
            self,
            "Detach this folder?",
            "The app will forget where this repository is. Nothing on disk is "
            "deleted, and you can attach it again at any time.",
            accept_text="Detach",
        ):
            return
        self.workspace.detach(self.repo)
        self.page.notify("Detached.", "success")
        self.refresh()
```

- [ ] **Step 2: Check it imports**

Run: `python -X utf8 -c "import sys; sys.path.insert(0,'.'); import app.ui.pages.repo_local; print('imports')"`
Expected: `imports`. A `ModuleNotFoundError` means a path in the imports is wrong; `...core` is `app.core` and `..widgets` is `app.ui.widgets`.

- [ ] **Step 3: Commit**

```bash
git add app/ui/pages/repo_local.py
git commit -m "Add the Local tab

Three states, one visible at a time: git missing, no working tree, and a
working tree with its status, commits and sync buttons.

Reading happens on a worker thread, and the errors it shows are git's own.
The changes list is read-only in this wave."
```

---

### Task 10: Wire the tab into the Repository page

**Files:**
- Modify: `app/ui/pages/repo_admin.py:13-47`, `:124-128`, `:205-214`
- Modify: `tests/repo_admin_test.py:105-108`

**Interfaces:**
- Consumes: `LocalTab`
- Produces: `RepoAdminPage.local: LocalTab`, `RepoAdminPage._load_local()`, `RepoAdminPage._on_tab_changed(index)`

- [ ] **Step 1: Update the existing assertion first**

`tests/repo_admin_test.py` currently asserts exactly five tabs, and adding one is what makes it fail. Change the assertion to six and name the new one:

```python
    check("the page has the six tabs",
          [page.tabs.tabText(i) for i in range(page.tabs.count())]
          == ["Files", "Branches", "Tags", "Collaborators", "Webhooks", "Local"],
          str([page.tabs.tabText(i) for i in range(page.tabs.count())]))
    check("the Local tab is reachable", isinstance(page.local, LocalTab))
```

Add `LocalTab` to that function's imports: `from app.ui.pages.repo_local import LocalTab`.

Run: `python -X utf8 tests/repo_admin_test.py`
Expected: FAIL on the tab list, and `AttributeError` on `page.local`.

- [ ] **Step 2: Add the tab**

In `app/ui/pages/repo_admin.py`:

```python
from .repo_local import LocalTab
```

Change the constant to describe the six tabs:

```python
TABS = ["Files", "Branches", "Tags", "Collaborators", "Webhooks", "Local"]
```

In `__init__`, after `self._build_webhooks_tab()`:

```python
        self._build_local_tab()
```

Extend `_load_all` so the new tab is reachable by index. The loader tuple must stay in the same order as the tabs:

```python
    def _load_all(self) -> None:
        index = self.tabs.currentIndex()
        loader = (
            self._load_files,
            self._load_branches_only,
            self._load_tags,
            self._load_collaborators,
            self._load_webhooks,
            self._load_local,
        )[index]
        loader()
```

Add the builder and the tab-change handler next to the webhooks builder:

```python
    # ----------------------------------------------------------------- local
    def _build_local_tab(self) -> None:
        # Appended last so every existing tab keeps its index: _load_all
        # dispatches by position, and inserting in the middle would silently
        # point five loaders at the wrong tabs.
        self.local = LocalTab(self)
        self.tabs.addTab(self.local, "Local")
        self.tabs.currentChanged.connect(self._on_tab_changed)

    def _on_tab_changed(self, index: int) -> None:
        if self.tabs.widget(index) is self.local:
            self._load_local()

    def _load_local(self) -> None:
        self.local.set_repo(self.repo)
        self.local.refresh()
```

- [ ] **Step 3: Run the two suites**

Run: `python -X utf8 tests/repo_admin_test.py`
Expected: six tabs, `LocalTab` reachable, no failures.

Run: `python -X utf8 tests/git_test.py`
Expected: still passes.

- [ ] **Step 4: Commit**

```bash
git add app/ui/pages/repo_admin.py tests/repo_admin_test.py
git commit -m "Put the Local tab on the Repository page

Appended last on purpose: the page dispatches by tab index, so inserting it
anywhere else would point the existing loaders at the wrong tabs without
raising."
```

---

### Task 11: UI assertions for the tab

**Files:**
- Modify: `tests/repo_admin_test.py`

**Interfaces:**
- Consumes: `RepoAdminPage.local`, `LocalTab._render_state`, `GitStatus`, `Commit`, `Workspace`
- Produces: nothing new

- [ ] **Step 1: Add the checks**

Inside `test_page`, after the webhook assertions and before `_settle`:

```python
    # --- the Local tab, rendered directly: the worker plumbing is the same
    # Task class every other page uses, so what needs asserting here is the
    # three-state display and the values it puts in the table.
    import tempfile

    from app.core.git import Commit, FileChange, GitStatus
    from app.core.workspace import Workspace

    local = page.local
    check("the Local tab starts with none of its three states shown",
          local.panel.isHidden() and local.chooser.isHidden() and local.missing.isHidden(),
          f"panel={local.panel.isHidden()} chooser={local.chooser.isHidden()} "
          f"missing={local.missing.isHidden()}")

    with tempfile.TemporaryDirectory() as tmp:
        workspaces = Workspace(ctx.config)
        workspaces.attach(repo, tmp)
        local.set_repo(repo)
        check("with a working tree attached the chooser can be skipped",
              local.workspace.path_for(repo) == Path(tmp).resolve(),
              str(local.workspace.path_for(repo)))

        status = GitStatus(branch="main", upstream="origin/main", ahead=2, behind=1)
        status.unstaged.append(FileChange(path="README.md", status="M"))
        status.untracked.append(FileChange(path="notes.txt", status="?"))
        local._render_state(
            {
                "kind": "ok",
                "path": Path(tmp),
                "status": status,
                "commits": [
                    Commit(sha="a" * 40, author="octocat", date="2026-01-01T00:00:00Z",
                           subject="first commit")
                ],
            }
        )
        check("the branch and upstream are shown", "main" in local.branch_label.text()
              and "origin/main" in local.branch_label.text(), local.branch_label.text())
        check("ahead and behind are shown", "2 ahead" in local.sync_label.text()
              and "1 behind" in local.sync_label.text(), local.sync_label.text())
        check("the change count is shown", "2 change" in local.clean_label.text(),
              local.clean_label.text())
        check("the commit table is filled", local.commits.rowCount() == 1,
              str(local.commits.rowCount()))
        check("a commit shows a short sha", local.commits.item(0, 0).text() == "a" * 7,
              local.commits.item(0, 0).text())
        check("the changes table is filled", local.changes.rowCount() == 2,
              str(local.changes.rowCount()))
        check("an untracked file is named untracked",
              local.changes.item(1, 2).text() == "untracked",
              local.changes.item(1, 2).text())

        detached = GitStatus(detached=True)
        local._render_state({"kind": "ok", "path": Path(tmp), "status": detached, "commits": []})
        check("a detached HEAD is named, not shown as a blank branch",
              "detached" in local.branch_label.text().lower(), local.branch_label.text())
        check("a detached HEAD says there is no upstream",
              "no upstream" in local.branch_label.text(), local.branch_label.text())

        local.workspace.detach(repo)
        local.refresh()
        check("detaching removes the registration", local.workspace.path_for(repo) is None)
```

Add `from pathlib import Path` to the imports at the top if it is not already there (it is, at line 12).

- [ ] **Step 2: Run it**

Run: `python -X utf8 tests/repo_admin_test.py`
Expected: every new check passes.

- [ ] **Step 3: Commit**

```bash
git add tests/repo_admin_test.py
git commit -m "Assert what the Local tab displays

Rendered directly with constructed state: the worker plumbing is the Task
class the other pages already use, so the thing worth testing is the three
states and the values that reach the tables."
```

---

### Task 12: Version, documentation, full verification and release

**Files:**
- Modify: `app/config.py:20`
- Modify: `README.md`
- Modify: `docs_src/pages/features.md`
- Modify: `docs_src/pages/install.md`
- Modify: `docs_src/pages/faq.md`
- Modify: `docs_src/pages/index.md`

**Interfaces:**
- Consumes: everything above
- Produces: `1.8.0` in the app and on the site

- [ ] **Step 1: Run the whole suite before touching anything**

Run: `python -X utf8 tests/run_all_tests.py`
Expected: every suite passes. Fix what fails before continuing; the version bump must not be the commit that broke a test.

- [ ] **Step 2: Bump the version**

```python
APP_VERSION = "1.8.0"
```

- [ ] **Step 3: Update the README**

In `README.md`, under `## What it does`, before the `### README Studio` heading, add:

```markdown
### Local workspace

Clone a repository into the app's folder, or attach a clone you already have,
and the new **Local** tab on the Repository page shows what is on disk: the
branch and its upstream, how many commits ahead or behind, the recent commit
log and every changed file.

**Pull** and **Push** work from there. Pull is fast-forward only, so the app
never creates a merge commit you did not ask for and did not see; a diverged
branch is reported instead. Push uses the branch's own upstream and sets it on
the first push.

This needs git installed. The app runs the git you already use rather than
bundling a copy, so worktrees, submodules and every configuration edge case
behave exactly as they do in your terminal. If git is not on `PATH` the tab
says so and links to the download page.

Your token never reaches a command line or `.git/config`: git reads it from the
child process's environment through a credential helper that names the
variable rather than the value.

Editing, diff, staging and committing are not in this release. They are the
next wave.
```

Also add `git` to the requirements wording in `## Running it from source` if it only lists Python:

If that section says only Python is needed, add one sentence: `The local workspace also needs git on PATH; everything else works without it.`

- [ ] **Step 4: Update the site pages**

In `docs_src/pages/features.md`:

1. Change `The app has ten pages.` to `The app has ten pages.` (unchanged — the Local tab is inside Repository, not a page).
2. In the `Map of the app` table, change the Repository row's description:

```markdown
| Repository | What is inside one repository: files, branches, tags, collaborators, webhooks, and the local working tree |
```

3. Add a new section immediately after the `### Webhooks` subsection and before `## Issues & pull requests`:

```markdown
### Local

The tab that makes this a desktop client rather than a page in a window. It
shows the repository as it exists on this machine.

**Getting a working tree.** Two buttons when nothing is attached yet:

- **Clone here** — clones into `data/repos/<owner>/<name>` next to the
  application, so a portable install keeps its clones with it.
- **Attach existing folder** — points the app at a clone you already have. It
  must be the root of the working tree, not a folder inside it.

Both write the same registry entry, so nothing else in the app needs to know
which one you used.

**What it shows.** The branch and its upstream, how many commits ahead or
behind, whether the working tree is clean, the fifty most recent commits, and
every changed file grouped as staged, unstaged, untracked or conflicted. A
detached HEAD is named as one rather than shown as a blank branch.

**Pull and push.** Pull is `git pull --ff-only --no-rebase`: if the branch
cannot fast-forward, it says so and leaves the tree alone instead of making a
merge commit you did not ask for. Push goes to the branch's own upstream, and
sets it on the first push. Both report git's own output.

**What it does not do yet.** Edit, diff, stage or commit. The changes list is
read-only in this release; editing is the next wave.

**git is required.** The app runs the git installed on the machine rather than
bundling its own, so worktrees, submodules and the rest behave exactly as they
do in a terminal. Without git on `PATH` the tab says so and links to the
download page; every other part of the app works without it.
```

4. In `## What is not here`, replace the "No offline mode" bullet's neighbours by adding:

```markdown
- **No editing or committing locally** — the Local tab shows the working tree
  and syncs it, but changing a file and making a commit happens in your editor
  and terminal for now
```

In `docs_src/pages/install.md`, under `## First run`, add:

```markdown
The **Local** tab needs git on `PATH`. Everything else works without it. If you
do not have git, install it from [git-scm.com](https://git-scm.com/downloads)
and reopen the app.
```

In `docs_src/pages/faq.md`, add a question before the last section:

```markdown
### Do I need git installed?

Only for the **Local** tab, which shows a working tree on disk and pulls or
pushes it. The app deliberately runs the git you already use instead of
bundling a copy: worktrees, submodules, your credential helper and every
configuration edge case then behave exactly as they do in your terminal. Every
other page talks to the GitHub API and works without git.
```

In `docs_src/pages/index.md`, add one line to the feature list where the other highlights are:

```markdown
- **A real working tree** — clone or attach a repository, see its status,
  commits and changes, and pull or push without opening a terminal
```

- [ ] **Step 5: Rebuild the site and run its checks**

Run: `python -X utf8 tools/build_docs.py`
Expected: every page written, no unresolved links.

Run: `node tools/verify_site_security.js`
Run: `node tools/verify_search.js`
Run: `node tools/verify_nav.js`
Expected: all pass with `0 failed`.

- [ ] **Step 6: Run the full suite again**

Run: `python -X utf8 tests/run_all_tests.py`
Expected: every suite reports PASS, including `git_test.py` and `docs_build_test.py`.

- [ ] **Step 7: Build the executable**

Run: `python -X utf8 build.py`
Expected: `dist/GitHubManager.exe` exists and its `FileVersion` reads `1.8.0`. Confirm with:

```powershell
(Get-Item dist\GitHubManager.exe).VersionInfo | Select-Object FileVersion, ProductVersion
```

- [ ] **Step 8: Commit and tag**

```bash
git add app/config.py README.md docs_src docs
git commit -m "Release 1.8.0: a local working tree

Clone or attach a repository, read its status, log and changes, and pull or
push it. Pull is fast-forward only; push sets the upstream on the first push.
The token travels in the child's environment, never in the arguments or
.git/config.

Local editing, diff and commit are the next wave."
git tag v1.8.0
git push
git push origin v1.8.0
```

- [ ] **Step 9: Publish the release**

```powershell
gh release create v1.8.0 dist\GitHubManager.exe --title "A real working tree" --notes @"
Clone a repository into the app's folder, or attach a clone you already have, and the new Local tab on the Repository page shows what is on disk: branch and upstream, commits ahead and behind, recent commits, and every changed file.

Pull is fast-forward only, so the app never creates a merge commit you did not ask for and did not see. Push uses the branch's own upstream and sets it on the first push.

**git is required for this tab.** The app runs the git already installed rather than bundling its own, so worktrees, submodules and your configuration behave exactly as they do in a terminal. Everything else in the app works without it.

We do not bundle git because it would roughly double the size of the executable and because the git you already use is better than the one we would pick for you.

Your token never reaches a command line or .git/config.

Editing, diff, staging and committing are not in this release; they are the next wave.

### Verification

- The credential on the wire is x-access-token:<token>, asserted against a local server that records the Authorization header.
- The token is in neither the process arguments nor .git/config.
- The status parser handles renamed files, paths with spaces and non-ASCII characters, detached HEAD, and a branch with no upstream.
- Pull and push are tested against a bare repository on local disk; no network is used.
"@
```

- [ ] **Step 10: Deploy the documentation site**

Run: `python -X utf8 tools/deploy_site.py --push --message "Document the local workspace"`
Expected: the build passes, the commit is pushed, and the live check confirms the new pages.

Then verify the live site is showing the new version:

```powershell
(Invoke-WebRequest -UseBasicParsing https://mrlurix.github.io/github-manager/features.html).Content -match "Clone here"
```

Expected: `True`. If it is `False`, the site is still serving from cache; CSS and fonts are cached for ten minutes, but HTML is not, so check that the push landed before assuming a cache.

---

## Self-Review

**Spec coverage**

| Spec section | Task |
| --- | --- |
| `app/core/git.py` API (`Git`, `GitRepo`, `status`, `log`, `pull`, `push`) | 2, 3, 4, 5 |
| `app/core/workspace.py` registry, attach/clone are one entry | 1 |
| Clone destination `data/repos/<owner>/<name>` | 1 |
| Full clone, not shallow | 6 |
| Attach-or-clone | 1, 9 |
| Auth out of argv and `.git/config` | 2, 7 |
| Empty `credential.helper=` reset | 2 |
| `--porcelain=v2 --branch -z` and the rename record | 3 |
| Log separators | 4 |
| Pull `--ff-only`, push to upstream or first push | 5 |
| Detached HEAD named | 3, 5, 9 |
| Local tab, three states | 9 |
| Status card, commits, changes, detach | 9 |
| Error table: git missing, not a repo, rejected push, no upstream, unreachable | 9 (each message path), 2/3/5 (the errors themselves) |
| Tests: real repository, auth server, formats, paths, UI | 3, 4, 5, 6, 7, 11 |
| Version 1.8.0, README, site | 12 |

**Type consistency**

- `Git.run(args, cwd=None, *, token="", timeout=120)` — used with those exact keywords in tasks 2-7.
- `GitRepo(path, git=None, *, token="")` — constructed that way in `read_state`, `_run`, `attach_folder`, and every test.
- `GitRepo.clone(source, destination, *, git=None, token="", timeout=1800)` — called with `git=` and `token=` only.
- `parse_status(raw) -> GitStatus` and `parse_log(raw) -> list[Commit]` — module-level, imported by name in the tests.
- `Workspace.attach(full_name, path) -> Path` and `.detach(full_name) -> None` — the UI uses the return value of `attach` only in tests.
- `LocalTab._render_state(state: dict)` — the test builds the same keys `read_state` produces: `kind`, `path`, `status`, `commits`.

**Placeholder scan**

No `TBD`, no "similar to Task N", no "add error handling" without the code. Every step that changes code contains the code.

**Known gap, stated rather than hidden**

Task 7 proves the credential mechanism against a local server. It does not prove that GitHub accepts the pair for a real personal access token, because no real token is available in this environment. Before announcing the release, run one pull or push against a real private repository and confirm it succeeds; if it does not, the release notes must not claim the tab works.
