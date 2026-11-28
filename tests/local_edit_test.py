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


def main() -> None:
    test_local_files()
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    raise SystemExit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
