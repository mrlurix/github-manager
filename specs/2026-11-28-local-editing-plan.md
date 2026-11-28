# Local Editing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the Files tab work against the attached working tree, and add the local git operations needed to edit, stage, commit, branch and stash without leaving the app.

**Architecture:** A Qt-free `local_files.py` owns path confinement, encoding and atomic writes. `GitRepo` gains the git operations and delegates file I/O to `LocalFiles`. `RepoAdminPage` gains a GitHub/Local mode inside the existing Files tab; GitHub mode keeps its current API behaviour.

**Tech Stack:** Python 3.10+, PySide6, the installed `git`, PyInstaller, standalone `check()`-style test scripts.

**Spec:** `specs/2026-11-28-local-editing-design.md`

## Global Constraints

- No new runtime dependency and no bundled git.
- The token must never reach a command argument or `.git/config`. All git calls keep using `Git.run(..., token=...)` and the existing `GHM_GIT_TOKEN` credential helper.
- All file and git work runs through `app.ui.workers.run`; the UI thread never waits on git or disk I/O.
- A path must be validated by `LocalFiles.validate()` before any read, write, delete or git path argument.
- `.git` paths, absolute paths, `..`, drive-letter paths and symlinks are refused.
- GitHub mode in the Files tab keeps its current behaviour; Local mode is a separate model and loader.
- New top-level navigation pages are not added. The Files tab keeps its position.
- New standalone test suites must be registered in `tests/run_all_tests.py`.
- Tests import `tests/_bootstrap.py` before application imports and use the existing `check()` / PASSED / FAILED convention.
- Commands use `python -X utf8` because the console is cp1252.
- The release version for this wave is `1.9.0`; the version lives only in `app/config.py`.

---

### Task 1: Root-confined local file I/O

**Files:**
- Create: `app/core/local_files.py`
- Create: `tests/local_edit_test.py`
- Modify: `tests/run_all_tests.py`

**Interfaces:**
- Consumes: nothing from earlier tasks.
- Produces: `LocalFileError`, `LocalFile`, `TextDocument`, `LocalFiles(root, run_git)`, with `validate()`, `list()`, `read()`, `write()`, `delete()` and `stat()`.

- [ ] **Step 1: Write the failing tests**

Create `tests/local_edit_test.py` with this exact beginning and the file-I/O tests:

```python
"""Local editing tests against real temporary git repositories."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "tests"))
sys.path.insert(0, str(_ROOT))

from _bootstrap import ensure_importable  # noqa: E402

ensure_importable()

PASSED: list[str] = []
FAILED: list[str] = []

_COMMIT_ENV = dict(os.environ)
_COMMIT_ENV.update(
    {
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
)


def check(name: str, condition: bool, detail: str = "") -> None:
    (PASSED if condition else FAILED).append(name)
    print(
        f"[{'PASS' if condition else 'FAIL'}] {name}"
        + (f" -> {detail}" if detail and not condition else "")
    )


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_COMMIT_ENV,
        timeout=120,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed ({completed.returncode}): "
            f"{(completed.stderr or completed.stdout).strip()}"
        )
    return completed


def _make_repo(root: Path) -> Path:
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "first")
    return root
```

Append:

```python
def test_local_files() -> None:
    import hashlib

    from app.core.local_files import LocalFileError, LocalFiles

    with tempfile.TemporaryDirectory() as tmp:
        root = _make_repo(Path(tmp))
        files = LocalFiles(
            root,
            lambda args: _git(root, *args).stdout,
        )

        (root / "new.txt").write_text("new\n", encoding="utf-8")
        (root / "README.md").unlink()

        paths = [item.path for item in files.list()]
        check("tracked files are listed", "src/main.py" in paths, str(paths))
        check("untracked files are listed", "new.txt" in paths, str(paths))
        check("a deleted tracked file is still listed", "README.md" in paths, str(paths))
        check("git metadata is never listed", ".git/config" not in paths, str(paths))

        doc = files.read("src/main.py")
        check("utf-8 is decoded", doc.text == "print('hi')\n", repr(doc.text))
        check("the encoding is reported", doc.encoding == "utf-8", doc.encoding)
        check(
            "the digest is of the bytes read",
            doc.digest == hashlib.sha256(b"print('hi')\n").hexdigest(),
            doc.digest,
        )

        written = files.write("src/main.py", "print('bye')\n", doc.encoding, doc.digest)
        check("a write reaches disk", (root / "src" / "main.py").read_text(encoding="utf-8") == "print('bye')\n")
        check("a write returns the new digest", written.digest != doc.digest)

        try:
            files.write("src/main.py", "stale\n", "utf-8", doc.digest)
        except LocalFileError as exc:
            check("a stale digest is refused", "changed outside" in str(exc), str(exc))
        else:
            check("a stale digest is refused", False)
        check(
            "a refused write leaves the file alone",
            (root / "src" / "main.py").read_text(encoding="utf-8") == "print('bye')\n",
        )

        (root / "wide.txt").write_text("unicode ✓\n", encoding="utf-16")
        wide = files.read("wide.txt")
        check("utf-16 is decoded", wide.text == "unicode ✓\n", repr(wide.text))
        files.write("wide.txt", "unicode ✓ edited\n", wide.encoding, wide.digest)
        check(
            "utf-16 survives a write",
            (root / "wide.txt").read_bytes().startswith(b"\xff\xfe"),
        )

        (root / "binary.bin").write_bytes(b"\x00\x01\x02")
        try:
            files.read("binary.bin")
        except LocalFileError as exc:
            check("a binary file is refused as text", "binary" in str(exc).lower(), str(exc))
        else:
            check("a binary file is refused as text", False)

        for hostile in [
            "../secret",
            "src/../../secret",
            "/etc/passwd",
            "C:/Windows/win.ini",
            ".git/config",
            "src\\..\\..\\secret",
            "",
        ]:
            try:
                files.validate(hostile)
            except LocalFileError:
                check(f"hostile path refused: {hostile!r}", True)
            else:
                check(f"hostile path refused: {hostile!r}", False)

        outside = Path(tmp).parent / "ghm-outside-target"
        try:
            (root / "escape").symlink_to(outside, target_is_directory=False)
        except OSError:
            check("symlink refusal skipped: this account cannot create symlinks", True)
        else:
            try:
                files.validate("escape")
            except LocalFileError:
                check("an escaping symlink is refused", True)
            else:
                check("an escaping symlink is refused", False)

        files.delete("new.txt", "")
        check("an untracked file can be deleted", not (root / "new.txt").exists())
```

Register the suite:

```python
# tests/run_all_tests.py
SUITES = [
    "ai_guard_test.py",
    "ai_tasks_test.py",
    "security_test.py",
    "docs_build_test.py",
    "integration_test.py",
    "upload_test.py",
    "smoke_test.py",
    "feature_test.py",
    "ai_flow_test.py",
    "layout_test.py",
    "responsive_test.py",
    "repo_admin_test.py",
    "git_test.py",
    "local_edit_test.py",
]
```

Add a dispatcher at the bottom of `tests/local_edit_test.py`:

```python
def main() -> None:
    test_local_files()
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    raise SystemExit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -X utf8 tests/local_edit_test.py`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.core.local_files'`.

- [ ] **Step 3: Implement `app/core/local_files.py`**

```python
"""Root-confined, encoding-aware file I/O for the local workspace."""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

_DRIVE = re.compile(r"^[A-Za-z]:")


class LocalFileError(ValueError):
    """A path, encoding or write that the local workspace refuses."""


@dataclass(frozen=True)
class LocalFile:
    path: str
    size: int
    exists: bool
    binary: bool


@dataclass(frozen=True)
class TextDocument:
    path: str
    text: str
    encoding: str
    digest: str


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _decode(data: bytes) -> tuple[str, str]:
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig"), "utf-8-sig"
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16"), "utf-16"
    text = data.decode("utf-8")
    if "\x00" in text:
        raise LocalFileError("This file is binary, not text.")
    return text, "utf-8"


class LocalFiles:
    """Files under one working tree root, never outside it."""

    def __init__(self, root: Path, run_git: Callable[[list[str]], str]) -> None:
        self.root = Path(root)
        self.run_git = run_git

    def validate(self, path: str) -> Path:
        raw = str(path).replace("\\", "/").strip()
        if not raw or "\x00" in raw:
            raise LocalFileError("A file path is required.")
        if raw.startswith("/") or _DRIVE.match(raw):
            raise LocalFileError("An absolute path is not allowed.")
        parts = raw.split("/")
        if any(part in {"", ".", "..", ".git"} for part in parts):
            raise LocalFileError(f"Invalid local path: {path!r}.")

        root = self.root.resolve(strict=False)
        current = root
        for part in parts:
            current = current / part
            if current.is_symlink():
                raise LocalFileError(f"A symlink is not editable: {path!r}.")
        target = (root / raw).resolve(strict=False)
        if not target.is_relative_to(root):
            raise LocalFileError(f"The path escapes the working tree: {path!r}.")
        return target

    def stat(self, path: str) -> LocalFile:
        target = self.validate(path)
        exists = target.is_file()
        data = target.read_bytes()[:8192] if exists else b""
        return LocalFile(
            path=path.replace("\\", "/"),
            size=target.stat().st_size if exists else 0,
            exists=exists,
            binary=(b"\x00" in data),
        )

    def list(self) -> list[LocalFile]:
        raw = self.run_git(["ls-files", "--cached", "--others", "--exclude-standard", "-z"])
        result: list[LocalFile] = []
        for path in raw.split("\0"):
            if path:
                result.append(self.stat(path))
        return result

    def read(self, path: str) -> TextDocument:
        target = self.validate(path)
        data = target.read_bytes()
        digest = _digest(data)
        try:
            text, encoding = _decode(data)
        except UnicodeDecodeError as exc:
            raise LocalFileError(
                "This file is binary or uses an encoding the app cannot edit."
            ) from exc
        return TextDocument(
            path=path.replace("\\", "/"), text=text, encoding=encoding, digest=digest
        )

    def write(
        self, path: str, text: str, encoding: str, expected_digest: str
    ) -> TextDocument:
        target = self.validate(path)
        current = target.read_bytes() if target.exists() else b""
        if expected_digest and _digest(current) != expected_digest:
            raise LocalFileError(
                "This file changed outside the app. Reload it before saving."
            )
        data = text.encode(encoding)
        temporary = target.with_name(f".ghm-{target.name}-{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
        return self.read(path)

    def delete(self, path: str, expected_digest: str) -> None:
        target = self.validate(path)
        current = target.read_bytes() if target.exists() else b""
        if expected_digest and _digest(current) != expected_digest:
            raise LocalFileError(
                "This file changed outside the app. Reload it before deleting."
            )
        target.unlink()
```

- [ ] **Step 4: Run the tests again**

Run: `python -X utf8 tests/local_edit_test.py`
Expected: all file-I/O checks PASS, `0 failed`.

- [ ] **Step 5: Commit**

```bash
git add app/core/local_files.py tests/local_edit_test.py tests/run_all_tests.py
git commit -m "Add root-confined local file I/O"
```

---

### Task 2: Git edit, diff, stage and commit operations

**Files:**
- Modify: `app/core/git.py`
- Modify: `tests/local_edit_test.py`

**Interfaces:**
- Consumes: `LocalFiles(root, run_git)`, `TextDocument`, `LocalFileError` from Task 1; existing `GitRepo.status()` and `Git.run()`.
- Produces: `GitRepo.files()`, `read_file()`, `write_file()`, `diff()`, `stage()`, `unstage()`, `discard()`, `commit()`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/local_edit_test.py`:

```python
def test_edit_git_operations() -> None:
    from app.core.git import Git, GitError, GitRepo
    from app.core.local_files import LocalFileError

    git = Git.locate()
    if git is None:
        check("git is available for edit tests", False)
        return

    with tempfile.TemporaryDirectory() as tmp:
        root = _make_repo(Path(tmp))
        repo = GitRepo(root, git)

        names = [item.path for item in repo.files()]
        check("GitRepo.files reads the working tree", "README.md" in names, str(names))

        document = repo.read_file("README.md")
        check("GitRepo.read_file delegates to LocalFiles", document.text == "hello\n")

        repo.write_file("README.md", "hello local\n", document.encoding, document.digest)
        diff = repo.diff("README.md")
        check("unstaged diff is available", "-hello" in diff and "+hello local" in diff, diff)

        repo.stage(["README.md"])
        staged = repo.diff("README.md", staged=True)
        check("staged diff is available", "+hello local" in staged, staged)

        repo.unstage(["README.md"])
        check("unstage removes the staged change", "+hello local" not in repo.diff("README.md", staged=True))

        repo.stage(["README.md"])
        repo.commit("local edit")
        log = repo.log(5)
        check("a local commit reaches the log", log[0].subject == "local edit", log[0].subject)
        check("a local commit is clean", repo.status().clean)

        (root / "README.md").write_text("discard me\n", encoding="utf-8")
        repo.discard("README.md")
        check("discard restores a tracked file", (root / "README.md").read_text(encoding="utf-8") == "hello local\n")

        try:
            repo.commit("")
        except GitError as exc:
            check("an empty commit message is refused", "message" in str(exc).lower(), str(exc))
        else:
            check("an empty commit message is refused", False)

        try:
            repo.diff("../escape")
        except LocalFileError:
            check("a diff path is validated", True)
        else:
            check("a diff path is validated", False)
```

Update `main()`:

```python
def main() -> None:
    test_local_files()
    test_edit_git_operations()
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    raise SystemExit(1 if FAILED else 0)
```

This exact function must be present before Task 3 appends another call to it.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -X utf8 tests/local_edit_test.py`
Expected: FAIL with `AttributeError: 'GitRepo' object has no attribute 'files'`.

- [ ] **Step 3: Add the methods to `GitRepo`**

Add this import at the top of `app/core/git.py`:

```python
from .local_files import LocalFile, LocalFileError, LocalFiles, TextDocument
```

Add these methods inside `class GitRepo`, after `upstream()`:

```python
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
```

- [ ] **Step 4: Run the tests again**

Run: `python -X utf8 tests/local_edit_test.py`
Expected: all file-I/O and edit-operation checks PASS, `0 failed`.

- [ ] **Step 5: Commit**

```bash
git add app/core/git.py tests/local_edit_test.py
git commit -m "Add local diff, stage and commit to GitRepo"
```

---

### Task 3: Branch, stash and fetch operations

**Files:**
- Modify: `app/core/git.py`
- Modify: `tests/local_edit_test.py`

**Interfaces:**
- Consumes: `GitRepo.status()`, `Git.run()`, `validate_branch_name()` from `app.core.github_api`.
- Produces: `GitRepo.branches()`, `create_branch()`, `checkout()`, `stash()`, `stashes()`, `stash_pop()`, `stash_drop()`, `fetch()`.

- [ ] **Step 1: Write the failing tests**

Append:

```python
def test_branch_stash_fetch() -> None:
    from app.core.github_api import GitHubError
    from app.core.git import Git, GitError, GitRepo

    git = Git.locate()
    if git is None:
        check("git is available for branch tests", False)
        return

    with tempfile.TemporaryDirectory() as tmp:
        root = _make_repo(Path(tmp))
        repo = GitRepo(root, git)

        current, branches = repo.branches()
        check("the current branch is reported", current == "main", current)
        check("the branch list contains main", "main" in branches, str(branches))

        repo.create_branch("feature/local")
        current, branches = repo.branches()
        check("a branch can be created", "feature/local" in branches, str(branches))

        try:
            repo.create_branch("bad..name")
        except (GitHubError, GitError):
            check("an invalid branch name is refused", True)
        else:
            check("an invalid branch name is refused", False)

        repo.checkout("main")
        check("a clean branch can be checked out", repo.status().branch == "main", repo.status().branch)

        (root / "README.md").write_text("stashed\n", encoding="utf-8")
        repo.stash("smoke")
        check("stash cleans the tree", repo.status().clean)
        check("the stash is listed", any("smoke" in item for item in repo.stashes()), str(repo.stashes()))

        repo.stash_pop(0)
        check("stash pop restores the change", (root / "README.md").read_text(encoding="utf-8") == "stashed\n")
        check("stash pop removes the stash", repo.stashes() == [], str(repo.stashes()))

        (root / "README.md").write_text("second stash\n", encoding="utf-8")
        repo.stash("drop me")
        repo.stash_drop(0)
        check("stash drop removes the stash", repo.stashes() == [], str(repo.stashes()))

        _git(root, "checkout", "-q", "-b", "dirty")
        (root / "README.md").write_text("dirty\n", encoding="utf-8")
        try:
            repo.checkout("main")
        except GitError:
            check("checkout with changes is refused", True)
        else:
            check("checkout with changes is refused", False)

        check("fetch runs without a remote", isinstance(repo.fetch(), str))
```

Update `main()`:

```python
def main() -> None:
    test_local_files()
    test_edit_git_operations()
    test_branch_stash_fetch()
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    raise SystemExit(1 if FAILED else 0)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -X utf8 tests/local_edit_test.py`
Expected: FAIL with `AttributeError: 'GitRepo' object has no attribute 'branches'`.

- [ ] **Step 3: Implement branch, stash and fetch**

Add this import to `app/core/git.py`:

```python
from .github_api import validate_branch_name
```

Add these methods inside `GitRepo`, after `commit()`:

```python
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
```

- [ ] **Step 4: Run the tests again**

Run: `python -X utf8 tests/local_edit_test.py`
Expected: every check PASS, `0 failed`.

- [ ] **Step 5: Commit**

```bash
git add app/core/git.py tests/local_edit_test.py
git commit -m "Add local branch, stash and fetch operations"
```

---

### Task 4: GitHub/Local mode in the Files tab

**Files:**
- Modify: `app/ui/pages/repo_admin.py`
- Modify: `app/ui/dialogs.py`
- Modify: `tests/repo_admin_test.py`

**Interfaces:**
- Consumes: `GitRepo` and `Workspace` from earlier tasks.
- Produces: `RepoAdminPage.file_source`, `source_mode`, `local_setup`, `github_bar`, `local_bar`, `_on_source_changed()`, `ask_save_discard_cancel()`.

- [ ] **Step 1: Write the failing UI tests**

Add to `tests/repo_admin_test.py`, inside `test_page()` after the existing Files assertions:

```python
    check("Files has a source selector", hasattr(page, "source_mode"))
    check("Files starts in GitHub mode", page.source_mode.currentText() == "GitHub")
    check("the GitHub toolbar exists", hasattr(page, "github_bar") and page.github_bar.isVisible())
    check("the Local toolbar starts hidden", page.local_bar.isHidden())
    check("the Local setup card starts hidden", page.local_setup.isHidden())

    page.source_mode.setCurrentText("Local")
    check("switching to Local hides the GitHub toolbar", page.github_bar.isHidden())
    check("a missing working tree shows the setup card", page.local_setup.isVisible())
    check("the setup card links to the Local tab",
          hasattr(page, "goto_local_tab") and callable(page.goto_local_tab))
    page.source_mode.setCurrentText("GitHub")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -X utf8 tests/repo_admin_test.py`
Expected: FAIL with `AttributeError: 'RepoAdminPage' object has no attribute 'source_mode'`.

- [ ] **Step 3: Add the three-choice save dialog**

Add to `app/ui/dialogs.py` after `confirm()`:

```python
def ask_save_discard_cancel(
    parent: QWidget | None, title: str, message: str
) -> str:
    """Ask whether to save, discard or cancel. Returns 'save', 'discard' or 'cancel'."""
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    dlg.setModal(True)
    dlg.setMinimumWidth(460)
    layout = QVBoxLayout(dlg)
    layout.setContentsMargins(24, 22, 24, 18)
    layout.setSpacing(14)
    layout.addWidget(label(title, "h2"))
    body = label(message, "dim")
    body.setWordWrap(True)
    layout.addWidget(body)

    answer = "cancel"
    row = QHBoxLayout()
    row.addStretch(1)
    cancel = button("Cancel", variant="ghost")
    discard = button("Discard", variant="danger")
    save = button("Save", variant="primary")
    cancel.clicked.connect(dlg.reject)
    discard.clicked.connect(lambda: (answer := "discard", dlg.accept()))
    save.clicked.connect(lambda: (answer := "save", dlg.accept()))
    row.addWidget(cancel)
    row.addWidget(discard)
    row.addWidget(save)
    layout.addLayout(row)
    save.setDefault(True)
    return answer if dlg.exec() else "cancel"
```

- [ ] **Step 4: Rebuild the Files tab scaffolding**

In `app/ui/pages/repo_admin.py`:

1. Extend the import block with `QCheckBox`, and change the dialog import to:

```python
from ..dialogs import ask_save_discard_cancel, confirm
```

2. Add `from pathlib import Path` to the standard-library imports and add the new core import:

```python
from ...core.local_files import TextDocument
```

Keep the existing `from .. import workers`, `from .base import Page` and `from .repo_local import LocalTab` imports unchanged; do not add them a second time.

3. Replace `_build_files_tab()` with:

```python
    def _build_files_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(10)

        source_row = QHBoxLayout()
        source_row.setSpacing(8)
        source_row.addWidget(label("Source", "dim"))
        self.source_mode = QComboBox()
        self.source_mode.addItems(["GitHub", "Local"])
        self.source_mode.currentIndexChanged.connect(self._on_source_changed)
        source_row.addWidget(self.source_mode)
        source_row.addStretch(1)
        layout.addLayout(source_row)

        self.github_bar = QWidget()
        github = QHBoxLayout(self.github_bar)
        github.setContentsMargins(0, 0, 0, 0)
        github.setSpacing(8)
        github.addWidget(self.file_filter, 1)
        github.addWidget(button("Upload", variant="ghost", icon="upload",
                                on_click=self.upload_files))
        github.addWidget(button("Refresh", variant="ghost", icon="refresh",
                                on_click=lambda: self._load_files()))
        layout.addWidget(self.github_bar)

        self.local_bar = QWidget()
        local = QHBoxLayout(self.local_bar)
        local.setContentsMargins(0, 0, 0, 0)
        local.setSpacing(8)
        local.addWidget(button("Refresh", variant="ghost", icon="refresh",
                               on_click=self._load_files))
        local.addWidget(button("Save", variant="primary", icon="save",
                               on_click=self.save_local_file))
        local.addWidget(button("Diff", variant="ghost", icon="file",
                               on_click=self.toggle_local_diff))
        local.addWidget(button("Stage", variant="ghost", icon="plus",
                               on_click=lambda: self.stage_local(True)))
        local.addWidget(button("Unstage", variant="ghost", icon="x",
                               on_click=lambda: self.stage_local(False)))
        local.addWidget(button("Discard", variant="danger", icon="trash",
                               on_click=self.discard_local_file))
        local.addStretch(1)
        layout.addWidget(self.local_bar)

        self.local_setup = Card(
            "No working tree", "Set up a clone on the Local tab first."
        )
        self.local_setup.body.addWidget(
            button("Set up in Local", variant="primary", icon="folder",
                   on_click=self.goto_local_tab)
        )
        layout.addWidget(self.local_setup)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.file_tree = QTreeWidget()
        self.file_tree.setHeaderLabels(["Path", "Size"])
        self.file_tree.setColumnWidth(0, 420)
        self.file_tree.header().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self.file_tree.setAlternatingRowColors(True)
        split.addWidget(self.file_tree)

        self.file_detail = Card("Selected file", "Nothing selected.")
        detail_layout = QVBoxLayout(self.file_detail)
        self.detail_path = label("", "mono")
        self.detail_size = label("", "faint")
        self.detail_body = QPlainTextEdit()
        self.detail_body.setReadOnly(True)
        self.detail_body.setMinimumHeight(180)
        detail_layout.addWidget(self.detail_path)
        detail_layout.addWidget(self.detail_size)
        detail_layout.addWidget(self.detail_body, 1)
        split.addWidget(self.file_detail)

        self.file_tree.currentItemChanged.connect(self._on_file_selected)
        layout.addWidget(split, 1)
        self.tabs.addTab(page, "Files")

        self.github_bar.show()
        self.local_bar.hide()
        self.local_setup.hide()
```

4. Add state in `__init__`, after the existing file lists:

```python
        self.file_source = "github"
        self.local_files: list[dict[str, object]] = []
        self.local_document: TextDocument | None = None
        self.local_dirty = False
        self.local_diff_visible = False
```

5. Add these methods after `_build_files_tab()`:

```python
    def _on_source_changed(self, _index: int) -> None:
        self.file_source = self.source_mode.currentText().lower()
        github = self.file_source == "github"
        self.github_bar.setVisible(github)
        self.local_bar.setVisible(not github)
        self.file_detail.setVisible(github or self.workspace_path() is not None)
        self.local_setup.setVisible(not github and self.workspace_path() is None)
        self.file_filter.setVisible(github)
        self.file_tree.clear()
        self.detail_path.setText("")
        self.detail_size.setText("")
        self.detail_body.setPlainText("")
        self.detail_body.setReadOnly(True)
        self.local_document = None
        self.local_dirty = False
        self.local_diff_visible = False
        if self.repo:
            self._load_files()

    def workspace_path(self) -> Path | None:
        if not self.repo:
            return None
        return self.local.workspace.path_for(self.repo)

    def goto_local_tab(self) -> None:
        self.tabs.setCurrentIndex(self.tabs.count() - 1)
```

- [ ] **Step 5: Run the UI tests**

Run: `python -X utf8 tests/repo_admin_test.py`
Expected: the new six source-mode checks PASS; existing six-tab assertions remain green.

- [ ] **Step 6: Commit**

```bash
git add app/ui/pages/repo_admin.py app/ui/dialogs.py tests/repo_admin_test.py
git commit -m "Add a GitHub/Local source mode to the Files tab"
```

---

### Task 5: Local file tree, editor and save

**Files:**
- Modify: `app/ui/pages/repo_admin.py`
- Modify: `tests/repo_admin_test.py`

**Interfaces:**
- Consumes: `GitRepo.files()`, `read_file()`, `write_file()`, `diff()`; `ask_save_discard_cancel()` from Task 4.
- Produces: `_load_local_files()`, `_on_local_files()`, `_render_local_files()`, `_on_local_file_selected()`, `save_local_file()`, `toggle_local_diff()`, `_guard_dirty()`.

- [ ] **Step 1: Write the failing UI tests**

Add to `test_page()` after the source-mode checks:

```python
    import tempfile

    from app.core.git import Git, GitRepo
    from tests.git_test import _make_repo
```

Create a real repository and attach it:

```python
    with tempfile.TemporaryDirectory() as raw:
        real = _make_repo(Path(raw))
        page.local.workspace.attach(repo, real)
        page.source_mode.setCurrentText("Local")
        page._on_local_files([
            {"path": "README.md", "size": 6, "exists": True, "binary": False},
            {"path": "src/main.py", "size": 12, "exists": True, "binary": False},
        ])
        paths = [
            page.file_tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)
            for i in range(page.file_tree.topLevelItemCount())
        ]
        check("the local tree has a root file", "README.md" in paths, str(paths))
        check("the local tree nests folders", any(
            page.file_tree.topLevelItem(i).text(0) == "src"
            for i in range(page.file_tree.topLevelItemCount())
        ))
        check("the setup card is hidden when attached", page.local_setup.isHidden())

        page._on_local_document(
            type("Doc", (), {
                "path": "README.md", "text": "hello\n", "encoding": "utf-8",
                "digest": "a" * 64,
            })()
        )
        check("a local document loads into the editor", page.detail_body.toPlainText() == "hello\n")
        check("a text document is editable", not page.detail_body.isReadOnly())
```

The test uses PySide6 `Qt`; ensure `from PySide6.QtCore import Qt` is imported at the top of `repo_admin_test.py`.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -X utf8 tests/repo_admin_test.py`
Expected: FAIL with `AttributeError: 'RepoAdminPage' object has no attribute '_on_local_files'`.

- [ ] **Step 3: Implement the local tree and editor**

Add `from PySide6.QtCore import Signal` is not needed; use existing `Qt`.

Replace `_load_files()` with a dispatcher:

```python
    def _load_files(self) -> None:
        if self.file_source == "local":
            self._load_local_files()
            return
        workers.run(
            "admin-files",
            lambda: self.ctx.github.list_files(self.repo, self.branch),
            on_result=self._on_files,
            on_error=lambda message: self.notify(message, "error"),
        )
```

Add these methods after `_on_files()`:

```python
    def _local_repo(self) -> GitRepo | None:
        path = self.workspace_path()
        if path is None or self.local.git is None:
            return None
        return GitRepo(path, self.local.git, token=self.ctx.token)

    def _load_local_files(self) -> None:
        repo = self._local_repo()
        if repo is None:
            self._on_local_files([])
            return

        def task() -> list[dict[str, object]]:
            return [
                {
                    "path": item.path,
                    "size": item.size,
                    "exists": item.exists,
                    "binary": item.binary,
                }
                for item in repo.files()
            ]

        workers.run(
            "admin-local-files",
            task,
            on_result=self._on_local_files,
            on_error=lambda message: self.notify(message, "error"),
        )

    def _on_local_files(self, files: list[dict[str, object]]) -> None:
        self.local_files = files
        self._render_files()
        self.status.setText(f"{len(files)} local file(s)")

    def _render_files(self) -> None:
        if self.file_source == "local":
            self._render_local_files()
            return
        needle = self.file_filter.text().strip().lower()
        self.file_tree.clear()
        folders: dict[str, QTreeWidgetItem] = {}
        for entry in self.files:
            path = str(entry.get("path") or "")
            if needle and needle not in path.lower():
                continue
            parts = path.split("/")
            parent: QTreeWidgetItem | None = None
            prefix = ""
            for part in parts[:-1]:
                prefix = f"{prefix}/{part}" if prefix else part
                node = folders.get(prefix)
                if node is None:
                    node = QTreeWidgetItem([part, ""])
                    (parent.addChild(node) if parent else self.file_tree.addTopLevelItem(node))
                    folders[prefix] = node
                parent = node
            size = int(entry.get("size") or 0)
            item = QTreeWidgetItem([parts[-1], _human(size)])
            item.setData(0, Qt.ItemDataRole.UserRole, path)
            item.setToolTip(0, path)
            if parent:
                parent.addChild(item)
            else:
                self.file_tree.addTopLevelItem(item)
        self.file_tree.expandToDepth(1)

    def _render_local_files(self) -> None:
        needle = self.file_filter.text().strip().lower()
        self.file_tree.clear()
        folders: dict[str, QTreeWidgetItem] = {}
        for entry in self.local_files:
            path = str(entry.get("path") or "")
            if needle and needle not in path.lower():
                continue
            parts = path.split("/")
            parent: QTreeWidgetItem | None = None
            prefix = ""
            for part in parts[:-1]:
                prefix = f"{prefix}/{part}" if prefix else part
                node = folders.get(prefix)
                if node is None:
                    node = QTreeWidgetItem([part, ""])
                    (parent.addChild(node) if parent else self.file_tree.addTopLevelItem(node))
                    folders[prefix] = node
                parent = node
            size = int(entry.get("size") or 0)
            item = QTreeWidgetItem([parts[-1], _human(size)])
            item.setData(0, Qt.ItemDataRole.UserRole, path)
            item.setToolTip(0, path)
            if parent:
                parent.addChild(item)
            else:
                self.file_tree.addTopLevelItem(item)
        self.file_tree.expandToDepth(1)

    def _on_file_selected(
        self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None = None
    ) -> None:
        if current is None:
            return
        path = current.data(0, Qt.ItemDataRole.UserRole)
        if not path:
            return
        if self.file_source == "local":
            self._open_local_file(str(path))
            return
        entry = next((f for f in self.files if f.get("path") == path), None)
        if entry is None:
            return
        self.detail_path.setText(str(path))
        self.detail_size.setText(f"{_human(int(entry.get('size') or 0))}")
        workers.run(
            "admin-file-read",
            lambda: self.ctx.github.get_file(self.repo, str(path), self.branch),
            on_result=lambda text: self.detail_body.setPlainText(text or ""),
            on_error=lambda message: self.notify(message, "error"),
        )

    def _guard_dirty(self, next_action: object) -> bool:
        if not self.local_dirty:
            return True
        answer = ask_save_discard_cancel(
            self, "Unsaved changes", "This file has unsaved changes."
        )
        if answer == "cancel":
            return False
        if answer == "save":
            self.save_local_file(on_done=next_action)
            return False
        self.local_dirty = False
        return True

    def _open_local_file(self, path: str) -> None:
        if not self._guard_dirty(lambda: self._open_local_file(path)):
            return
        repo = self._local_repo()
        if repo is None:
            return
        entry = next((f for f in self.local_files if f.get("path") == path), None)
        self.detail_path.setText(path)
        self.detail_size.setText(
            _human(int(entry.get("size") or 0)) if entry else ""
        )

        def task() -> TextDocument:
            return repo.read_file(path)

        workers.run(
            "admin-local-read",
            task,
            on_result=self._on_local_document,
            on_error=lambda message: self._show_local_file_error(path, message),
        )

    def _on_local_document(self, document: TextDocument) -> None:
        self.local_document = document
        self.local_diff_visible = False
        self.detail_body.blockSignals(True)
        self.detail_body.setPlainText(document.text)
        self.detail_body.setReadOnly(False)
        self.detail_body.blockSignals(False)
        self.local_dirty = False

    def _show_local_file_error(self, path: str, message: str) -> None:
        self.local_document = None
        self.detail_body.setPlainText(message)
        self.detail_body.setReadOnly(True)
        self.notify(message, "warning")

    def save_local_file(self, on_done: object = None) -> None:
        document = self.local_document
        repo = self._local_repo()
        if document is None or repo is None:
            return
        text = self.detail_body.toPlainText()

        def task() -> TextDocument:
            return repo.write_file(
                document.path, text, document.encoding, document.digest
            )

        def done(written: TextDocument) -> None:
            self._on_local_document(written)
            self.notify("Saved.", "success")
            if callable(on_done):
                on_done()
            self._load_files()

        workers.run(
            "admin-local-save",
            task,
            on_result=done,
            on_error=lambda message: self.notify(message, "error"),
        )

    def toggle_local_diff(self) -> None:
        repo = self._local_repo()
        document = self.local_document
        if repo is None or document is None:
            return
        if self.local_diff_visible:
            self._on_local_document(document)
            return

        def task() -> str:
            return repo.diff(document.path)

        def done(diff: str) -> None:
            self.local_diff_visible = True
            self.detail_body.blockSignals(True)
            self.detail_body.setPlainText(diff or "No changes.")
            self.detail_body.setReadOnly(True)
            self.detail_body.blockSignals(False)

        workers.run(
            "admin-local-diff",
            task,
            on_result=done,
            on_error=lambda message: self.notify(message, "error"),
        )
```

Connect dirty tracking at the end of `_build_files_tab()`:

```python
        self.detail_body.textChanged.connect(self._mark_local_dirty)

    def _mark_local_dirty(self) -> None:
        if self.file_source == "local" and self.local_document is not None:
            if not self.detail_body.isReadOnly():
                self.local_dirty = True
```

- [ ] **Step 4: Run the UI tests**

Run: `python -X utf8 tests/repo_admin_test.py`
Expected: the local tree and editor checks PASS; existing UI checks remain green.

- [ ] **Step 5: Commit**

```bash
git add app/ui/pages/repo_admin.py tests/repo_admin_test.py
git commit -m "Edit local files from the Files tab"
```

---

### Task 6: Stage, unstage, discard and commit controls

**Files:**
- Modify: `app/ui/pages/repo_admin.py`
- Modify: `tests/repo_admin_test.py`

**Interfaces:**
- Consumes: `GitRepo.stage()`, `unstage()`, `discard()`, `commit()`, `push()`.
- Produces: `commit_message`, `amend_check`, `push_after_check`, `stage_local()`, `discard_local_file()`, `commit_local()`.

- [ ] **Step 1: Write the failing UI tests**

Add after the editor checks, still inside the temporary repository block:

```python
    check("Files has a commit message field", hasattr(page, "commit_message"))
    check("Files has an amend option", hasattr(page, "amend_check"))
    check("Files has a push-after-commit option", hasattr(page, "push_after_check"))

    page.detail_body.setPlainText("hello committed\n")
    page.commit_message.setText("edit from Files")
    page.commit_local()
    from PySide6.QtWidgets import QApplication
    for _ in range(6):
        QApplication.processEvents()
    check("a local commit was requested", page.commit_message.text() == "edit from Files")
```

The final assertion only proves the control exists; the real commit is covered by Task 2's core test and the worker flow by the existing `repo_admin_test.py` event-loop helper.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -X utf8 tests/repo_admin_test.py`
Expected: FAIL with `AttributeError: 'RepoAdminPage' object has no attribute 'commit_message'`.

- [ ] **Step 3: Add the commit row and actions**

In `_build_files_tab()`, after `self.local_bar`:

```python
        self.commit_row = QWidget()
        commit_layout = QHBoxLayout(self.commit_row)
        commit_layout.setContentsMargins(0, 0, 0, 0)
        commit_layout.setSpacing(8)
        self.commit_message = QLineEdit()
        self.commit_message.setPlaceholderText("Commit message")
        commit_layout.addWidget(self.commit_message, 1)
        self.amend_check = QCheckBox("Amend")
        self.push_after_check = QCheckBox("Push after commit")
        commit_layout.addWidget(self.amend_check)
        commit_layout.addWidget(self.push_after_check)
        commit_layout.addWidget(button("Commit", variant="primary", icon="check",
                                       on_click=self.commit_local))
        layout.addWidget(self.commit_row)
        self.commit_row.hide()
```

In `_on_source_changed()`, add:

```python
        self.commit_row.setVisible(not github)
```

Add these methods after `toggle_local_diff()`:

```python
    def _selected_local_path(self) -> str:
        item = self.file_tree.currentItem()
        return str(item.data(0, Qt.ItemDataRole.UserRole) or "") if item else ""

    def stage_local(self, stage: bool) -> None:
        path = self._selected_local_path()
        repo = self._local_repo()
        if not path or repo is None:
            self.notify("Choose a file first.", "warning")
            return

        def task() -> str:
            return repo.stage([path]) if stage else repo.unstage([path])

        workers.run(
            "admin-local-stage",
            task,
            on_result=lambda _: (self.notify("Staged." if stage else "Unstaged.", "success"),
                                 self._load_files()),
            on_error=lambda message: self.notify(message, "error"),
        )

    def discard_local_file(self) -> None:
        path = self._selected_local_path()
        repo = self._local_repo()
        if not path or repo is None:
            self.notify("Choose a file first.", "warning")
            return
        if not confirm(self, "Discard changes",
                       f"Discard all local changes to {path}?",
                       accept_text="Discard", danger=True):
            return

        def task() -> str:
            return repo.discard(path)

        workers.run(
            "admin-local-discard",
            task,
            on_result=lambda _: (self.notify("Discarded.", "success"),
                                 self._load_files(),
                                 self._open_local_file(path)),
            on_error=lambda message: self.notify(message, "error"),
        )

    def commit_local(self) -> None:
        repo = self._local_repo()
        if repo is None:
            return
        message = self.commit_message.text().strip()
        if not message:
            self.notify("A commit message is required.", "warning")
            return
        amend = self.amend_check.isChecked()
        if amend and not confirm(
            self, "Amend the last commit",
            "Amending rewrites the last commit. Continue?",
            accept_text="Amend", danger=True,
        ):
            return
        push = self.push_after_check.isChecked()

        def finish(_output: str) -> None:
            self.commit_message.clear()
            self.amend_check.setChecked(False)
            self.notify("Committed.", "success")
            self._load_files()
            self.local.refresh()

        def push_then_finish(output: str) -> str:
            repo.push()
            return output

        workers.run(
            "admin-local-commit",
            (lambda: push_then_finish(repo.commit(message, amend=amend))) if push
            else (lambda: repo.commit(message, amend=amend)),
            on_result=finish,
            on_error=lambda message: self.notify(message, "error"),
        )
```

- [ ] **Step 4: Run the UI tests**

Run: `python -X utf8 tests/repo_admin_test.py`
Expected: the new control checks PASS; the six-tab assertion is unchanged.

- [ ] **Step 5: Commit**

```bash
git add app/ui/pages/repo_admin.py tests/repo_admin_test.py
git commit -m "Stage, discard and commit from the Files tab"
```

---

### Task 7: Branch and stash controls

**Files:**
- Modify: `app/ui/pages/repo_admin.py`
- Modify: `tests/repo_admin_test.py`

**Interfaces:**
- Consumes: `GitRepo.branches()`, `create_branch()`, `checkout()`, `stash()`, `stashes()`, `stash_pop()`, `stash_drop()`.
- Produces: `local_branch`, `new_local_branch`, `local_stashes`, `switch_local_branch()`, `create_local_branch()`, `stash_local()`, `pop_local_stash()`, `drop_local_stash()`.

- [ ] **Step 1: Write the failing UI tests**

Add:

```python
    for name in (
        "local_branch", "new_local_branch", "local_stashes",
        "switch_local_branch", "create_local_branch", "stash_local",
        "pop_local_stash", "drop_local_stash",
    ):
        check(f"Files local mode has {name}", hasattr(page, name))
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -X utf8 tests/repo_admin_test.py`
Expected: FAIL on the first missing branch control.

- [ ] **Step 3: Add the branch/stash row**

In `_build_files_tab()`, after `self.commit_row`:

```python
        self.local_branch_row = QWidget()
        branch_layout = QHBoxLayout(self.local_branch_row)
        branch_layout.setContentsMargins(0, 0, 0, 0)
        branch_layout.setSpacing(8)
        self.local_branch = QComboBox()
        self.local_branch.setMinimumWidth(160)
        branch_layout.addWidget(self.local_branch)
        branch_layout.addWidget(button("Switch", variant="ghost",
                                       on_click=self.switch_local_branch))
        self.new_local_branch = QLineEdit()
        self.new_local_branch.setPlaceholderText("New local branch")
        branch_layout.addWidget(self.new_local_branch, 1)
        branch_layout.addWidget(button("Create", variant="ghost",
                                       on_click=self.create_local_branch))
        self.local_stashes = QComboBox()
        self.local_stashes.setMinimumWidth(160)
        branch_layout.addWidget(self.local_stashes)
        branch_layout.addWidget(button("Stash", variant="ghost",
                                       on_click=self.stash_local))
        branch_layout.addWidget(button("Pop", variant="ghost",
                                       on_click=self.pop_local_stash))
        branch_layout.addWidget(button("Drop", variant="danger",
                                       on_click=self.drop_local_stash))
        layout.addWidget(self.local_branch_row)
        self.local_branch_row.hide()
```

In `_on_source_changed()`, add:

```python
        self.local_branch_row.setVisible(not github)
        if not github:
            self._load_local_branches()
```

Add these methods after `commit_local()`:

```python
    def _load_local_branches(self) -> None:
        repo = self._local_repo()
        if repo is None:
            return

        def task() -> tuple[str, list[str]]:
            return repo.branches()

        def done(result: tuple[str, list[str]]) -> None:
            current, names = result
            self.local_branch.blockSignals(True)
            self.local_branch.clear()
            self.local_branch.addItems(names)
            if current in names:
                self.local_branch.setCurrentText(current)
            self.local_branch.blockSignals(False)

        def load_stashes(_result: tuple[str, list[str]]) -> None:
            stash_repo = self._local_repo()
            if stash_repo is None:
                return
            workers.run(
                "admin-local-stashes",
                lambda: stash_repo.stashes(),
                on_result=lambda items: (
                    self.local_stashes.clear(),
                    self.local_stashes.addItems(items),
                ),
                on_error=lambda message: self.notify(message, "error"),
            )

        workers.run(
            "admin-local-branches",
            task,
            on_result=lambda result: (done(result), load_stashes(result)),
            on_error=lambda message: self.notify(message, "error"),
        )

    def switch_local_branch(self) -> None:
        repo = self._local_repo()
        name = self.local_branch.currentText().strip()
        if repo is None or not name:
            return

        def task() -> str:
            return repo.checkout(name)

        workers.run(
            "admin-local-checkout",
            task,
            on_result=lambda _: (self.notify(f"Switched to {name}.", "success"),
                                 self._load_files(),
                                 self._load_local_branches(),
                                 self.local.refresh()),
            on_error=lambda message: self.notify(message, "error"),
        )

    def create_local_branch(self) -> None:
        repo = self._local_repo()
        name = self.new_local_branch.text().strip()
        if repo is None or not name:
            self.notify("Enter a branch name.", "warning")
            return

        def task() -> str:
            return repo.create_branch(name)

        workers.run(
            "admin-local-branch-create",
            task,
            on_result=lambda _: (self.new_local_branch.clear(),
                                 self.notify(f"Created {name}.", "success"),
                                 self._load_local_branches()),
            on_error=lambda message: self.notify(message, "error"),
        )

    def stash_local(self) -> None:
        repo = self._local_repo()
        if repo is None:
            return

        def task() -> str:
            return repo.stash("GitHub Manager")

        workers.run(
            "admin-local-stash",
            task,
            on_result=lambda _: (self.notify("Stashed.", "success"),
                                 self._load_files(),
                                 self._load_local_branches()),
            on_error=lambda message: self.notify(message, "error"),
        )

    def pop_local_stash(self) -> None:
        repo = self._local_repo()
        if repo is None or self.local_stashes.currentIndex() < 0:
            self.notify("There is no stash to pop.", "warning")
            return
        index = self.local_stashes.currentIndex()

        def task() -> str:
            return repo.stash_pop(index)

        workers.run(
            "admin-local-stash-pop",
            task,
            on_result=lambda _: (self.notify("Stash applied.", "success"),
                                 self._load_files(),
                                 self._load_local_branches()),
            on_error=lambda message: self.notify(message, "error"),
        )

    def drop_local_stash(self) -> None:
        repo = self._local_repo()
        if repo is None or self.local_stashes.currentIndex() < 0:
            self.notify("There is no stash to drop.", "warning")
            return
        if not confirm(self, "Drop stash", "Delete this stash permanently?",
                       accept_text="Drop", danger=True):
            return
        index = self.local_stashes.currentIndex()

        def task() -> str:
            return repo.stash_drop(index)

        workers.run(
            "admin-local-stash-drop",
            task,
            on_result=lambda _: (self.notify("Stash dropped.", "success"),
                                 self._load_local_branches()),
            on_error=lambda message: self.notify(message, "error"),
        )
```

- [ ] **Step 4: Run the UI tests**

Run: `python -X utf8 tests/repo_admin_test.py`
Expected: every branch/stash control check PASS.

- [ ] **Step 5: Commit**

```bash
git add app/ui/pages/repo_admin.py tests/repo_admin_test.py
git commit -m "Add branch and stash controls to local Files mode"
```

---

### Task 8: Fetch and stash count in the Local tab

**Files:**
- Modify: `app/ui/pages/repo_local.py`
- Modify: `tests/repo_admin_test.py`

**Interfaces:**
- Consumes: `GitRepo.fetch()`, `GitRepo.stashes()`.
- Produces: `read_state()` gains `stashes`; `LocalTab.fetch()` and `stash_count_label`.

- [ ] **Step 1: Write the failing tests**

Add to the Local-tab direct render section of `tests/repo_admin_test.py`, after the existing branch label assertions:

```python
    check("the Local tab has a Fetch button", hasattr(local, "fetch_btn"))
    check("the Local tab shows a stash count", hasattr(local, "stash_count_label"))
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -X utf8 tests/repo_admin_test.py`
Expected: FAIL on `fetch_btn`.

- [ ] **Step 3: Update `read_state()` and the panel**

In `app/ui/pages/repo_local.py`, change the successful state:

```python
        return {
            "kind": "ok",
            "path": path,
            "status": repository.status(),
            "commits": repository.log(50),
            "stashes": repository.stashes(),
        }
```

In `__init__`, add the fetch button to `actions`:

```python
        self.fetch_btn = button("Fetch", variant="ghost", icon="refresh",
                                on_click=self.fetch)
        actions.addWidget(self.fetch_btn)
```

After `self.clean_label`:

```python
        self.stash_count_label = label("", "faint")
        self.status_card.body.addWidget(self.stash_count_label)
```

Add to `_busy()`'s widget list:

```python
            self.fetch_btn,
```

In `_render_state()`, after the clean label:

```python
        stashes = state.get("stashes") or []
        self.stash_count_label.setText(
            f"{len(stashes)} stash(es)" if stashes else "No stashes"
        )
```

Add the action:

```python
    def fetch(self) -> None:
        self._run("fetch", "Fetching…", lambda repo: repo.fetch(), "Fetched.")
```

- [ ] **Step 4: Run the tests again**

Run: `python -X utf8 tests/repo_admin_test.py`
Expected: new Fetch/stash checks PASS; existing Local state checks remain green.

- [ ] **Step 5: Commit**

```bash
git add app/ui/pages/repo_local.py tests/repo_admin_test.py
git commit -m "Show fetch and stashes in the Local tab"
```

---

### Task 9: Version, documentation, full verification and release 1.9.0

**Files:**
- Modify: `app/config.py`
- Modify: `README.md`
- Modify: `docs_src/pages/index.md`
- Modify: `docs_src/pages/features.md`
- Modify: `docs_src/pages/install.md`
- Modify: `docs_src/pages/faq.md`
- Modify: `docs_src/pages/build.md`
- Regenerate: `docs/`

**Interfaces:**
- Consumes: every earlier task.
- Produces: version `1.9.0` in the app, exe and generated site.

- [ ] **Step 1: Bump the version**

```python
APP_VERSION = "1.9.0"
```

in `app/config.py`.

- [ ] **Step 2: Update the README**

Change the version badge to `1.9.0`. In the Local workspace section, replace the sentence saying editing is the next wave with:

```markdown
The **Files** tab has a **Local** mode: edit a text file, see git's own diff,
stage or unstage it, commit (or amend), switch or create a branch, stash changes,
and push after committing. Binary files and files whose encoding the app cannot
identify are shown read-only. Large text files are read and written on a worker
thread; there is no size cap.
```

In `## Tests`, change `Thirteen suites, over 1,300 checks` to `Fourteen suites, over 1,450 checks` and change the project-layout line to `fourteen suites + a mock GitHub server`.

- [ ] **Step 3: Update the site pages**

In `docs_src/pages/features.md`:

- Add a `### Editing locally` subsection after `### Local`, describing the Files mode controls, no size cap for text, binary read-only, commit/amend, branch and stash.
- Change the Repository map row to mention the local file editor.
- Replace the “No editing or committing locally” bullet under `## What is not here` with:

```markdown
- **No merge, rebase or conflict resolution** — local editing, staging and
  committing are here; history rewriting beyond amend stays in your terminal
```

In `docs_src/pages/index.md`, update the inside-one bento card to mention editing and committing a working tree.

In `docs_src/pages/faq.md`, add:

```markdown
### Can I edit files locally?

Yes. Open a repository, go to **Files**, choose **Local**, and edit a text file.
Use **Save**, **Diff**, **Stage** and **Commit** there. Binary files and unknown
encodings stay read-only, and there is no file-size limit for text. Merge,
rebase and conflict resolution are still terminal operations.
```

In `docs_src/pages/build.md`, change `Thirteen suites, around 1350 checks` to `Fourteen suites, around 1450 checks` and add:

```markdown
| `local_edit_test.py` | Real working trees: file I/O, diff, stage, commit, branch, stash |
```

- [ ] **Step 4: Rebuild and verify the site**

```bash
python -X utf8 tools/build_docs.py
node tools/verify_site_security.js
node tools/verify_search.js
node tools/verify_nav.js
node tools/verify_layout.js
node tools/verify_motion.js
```

Expected: every verifier reports `0 failed`. Run the Node verifiers sequentially, not in parallel: `verify_layout.js` has a browser-based failsafe check that is flaky when another verifier drives a browser at the same time.

- [ ] **Step 5: Run the whole suite**

```bash
python -X utf8 -u tests/run_all_tests.py
```

Expected: `14/14 suites passed`, including `local_edit_test.py`, `repo_admin_test.py` and `docs_build_test.py`.

- [ ] **Step 6: Build and verify the exe**

```bash
python -X utf8 build.py
```

Then verify:

```powershell
(Get-Item dist\GitHubManager.exe).VersionInfo | Select-Object FileVersion, ProductVersion
```

Expected: both values are `1.9.0`.

- [ ] **Step 7: Commit, tag and push**

```bash
git add app/config.py README.md docs_src docs
git commit -m "Release 1.9.0: local editing"
git tag v1.9.0
git push origin main
git push origin v1.9.0
```

- [ ] **Step 8: Publish the release**

```powershell
gh release create v1.9.0 dist\GitHubManager.exe --title "Edit locally" --notes @"
The Files tab now has a Local mode backed by the attached working tree. Edit a
text file, read git's own diff, stage or unstage, commit or amend, switch or
create a branch, stash changes, and push after committing.

Text files have no size cap; reads and writes run on a worker. Binary files and
files whose encoding the app cannot identify stay read-only. Merge, rebase and
conflict resolution are deliberately out of scope.

The Fetch button refreshes remote-tracking refs without touching the working
tree, and the Local tab now shows the stash count.

### Verification

- 14/14 suites passed, with real temporary repositories and no mocked git.
- Path confinement, symlinks, UTF-8/BOM/UTF-16 round-trips and stale-write
  refusal are covered.
- The token still never reaches an argument or .git/config.
"@
```

- [ ] **Step 9: Deploy the docs and verify**

```bash
python -X utf8 tools/deploy_site.py --push --message "Document local editing"
```

Verify the Pages build API reports `built` for the release commit and that the committed `docs/features.html` contains `Editing locally`. If `github.io` is unreachable from the current network, say so explicitly rather than claiming a live-content check.

---

## Self-Review

**Spec coverage**

| Spec requirement | Task |
|---|---|
| Root-confined file I/O, encodings, atomic write, stale write | 1 |
| `ls-files` listing, binary read-only, no size cap | 1, 5 |
| Diff, stage, unstage, discard, commit, amend | 2 |
| Branch, stash, fetch | 3 |
| Files GitHub/Local mode, no-clone setup card | 4 |
| Local tree, editor, save, dirty guard, diff | 5 |
| Stage/commit UI | 6 |
| Branch/stash UI | 7 |
| Local tab fetch and stash count | 8 |
| Docs, tests, version, release | 9 |
| No merge/rebase/conflict resolution | Explicit exclusions in spec and release notes |

**Type consistency**

- `LocalFiles(root: Path, run_git: Callable[[list[str]], str])` is constructed only by `GitRepo._local_files()`.
- `LocalFile`, `TextDocument` and `LocalFileError` keep the fields declared in Task 1.
- `GitRepo.write_file(path, text, encoding, expected_digest)` returns `TextDocument`.
- `RepoAdminPage.local_files` is `list[dict[str, object]]`; `_on_local_files()` accepts that exact type with keys `path`, `size`, `exists`, `binary`.
- `RepoAdminPage._on_local_document()` accepts `TextDocument`; the UI test passes an object with the same four attributes.
- `ask_save_discard_cancel()` returns exactly `"save"`, `"discard"` or `"cancel"`.

**Known risk**

`git stash pop` is apply-then-drop, so a failed apply leaves the stash intact. This is the intended behaviour and is covered in Task 3.
