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
    (root / "README.md").write_bytes(b"hello\n")
    (root / "src").mkdir()
    (root / "src" / "main.py").write_bytes(b"print('hi')\n")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "first")
    return root


def test_local_files() -> None:
    import hashlib

    from app.core.local_files import LocalFileError, LocalFiles

    with tempfile.TemporaryDirectory() as tmp:
        root = _make_repo(Path(tmp))
        files = LocalFiles(
            root,
            lambda args: _git(root, *args).stdout,
        )

        (root / "new.txt").write_bytes(b"new\n")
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

        (root / "wide.txt").write_bytes("unicode ✓\n".encode("utf-16"))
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

        (root / "README.md").write_bytes(b"discard me\n")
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

        (root / "README.md").write_bytes(b"stashed\n")
        repo.stash("smoke")
        check("stash cleans the tree", repo.status().clean)
        check("the stash is listed", any("smoke" in item for item in repo.stashes()), str(repo.stashes()))

        repo.stash_pop(0)
        check("stash pop restores the change", (root / "README.md").read_text(encoding="utf-8") == "stashed\n")
        check("stash pop removes the stash", repo.stashes() == [], str(repo.stashes()))

        (root / "README.md").write_bytes(b"second stash\n")
        repo.stash("drop me")
        repo.stash_drop(0)
        check("stash drop removes the stash", repo.stashes() == [], str(repo.stashes()))

        _git(root, "checkout", "-q", "-b", "dirty")
        (root / "README.md").write_bytes(b"dirty\n")
        try:
            repo.checkout("main")
        except GitError:
            check("checkout with changes is refused", True)
        else:
            check("checkout with changes is refused", False)

        check("fetch runs without a remote", isinstance(repo.fetch(), str))


def main() -> None:
    test_local_files()
    test_edit_git_operations()
    test_branch_stash_fetch()
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    raise SystemExit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
