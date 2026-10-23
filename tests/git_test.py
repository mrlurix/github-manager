"""Local git workspace tests.

No network and no mocking of git itself: a real repository is built in a
temporary directory with the git on this machine, because the thing most likely
to break is not our logic but our reading of git's output format.

The one place a socket listener is used is the authentication test, where a
local HTTP server stands in for GitHub and records the Authorization header it
receives. That asserts the exact pair on the wire instead of assuming it.
"""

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
    """Run git as part of a test's setup.

    Setup commands are expected to succeed. A silent failure here is how a test
    ends up asserting against a repository that was never in the state the test
    believed it was in, so a non-zero exit is an error rather than a return
    value to ignore.
    """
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


def _make_repo(root: Path) -> None:
    """A repository with one commit, built with the real git."""
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    (root / "b.txt").write_text("two\n", encoding="utf-8")
    (root / "c.txt").write_text("three\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "first commit")


# --------------------------------------------------------------- the registry
def test_workspace() -> None:
    from app.config import ConfigStore, Settings
    from app.core.workspace import (
        RegistryError,
        Workspace,
        clone_destination,
        clone_url_for,
        default_root,
    )

    # --- settings round-trip
    settings = Settings.from_dict(
        {"local_repos": {"octocat/Hello-World": "C:/work/hello"}}
    )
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
    check(
        "the default root sits under the data folder",
        str(default_root()).endswith("repos"),
        str(default_root()),
    )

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
        check(
            "detach of an unknown repository is harmless",
            registry.detach("nobody/nothing") is None,
        )


# ------------------------------------------------------------- the executable
def test_git_service() -> None:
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
    with tempfile.TemporaryDirectory() as tmp:
        try:
            git.run(["rev-parse", "--show-toplevel"], cwd=Path(tmp))
        except GitError as exc:
            check("a failing command raises GitError", True)
            check(
                "the error carries a return code",
                exc.returncode not in (None, 0),
                str(exc.returncode),
            )
            check(
                "the error carries git's stderr",
                "not a git repository" in str(exc),
                str(exc),
            )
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
    check(
        "the token is not in the command arguments",
        "ghp_TESTTOKEN" not in " ".join(command),
        str(command),
    )
    check(
        "the helper names the variable, not the value",
        "$GHM_GIT_TOKEN" in " ".join(command),
    )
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


# -------------------------------------------------------------------- status
def test_status() -> None:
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
        _git(root, "add", "b.txt")
        (root / "new file with space.txt").write_text("x\n", encoding="utf-8")
        _git(root, "mv", "c.txt", "c renamed.txt")

        status = repo.status()
        check(
            "an unstaged change is listed",
            [c.path for c in status.unstaged] == ["a.txt"],
            str([c.path for c in status.unstaged]),
        )
        check(
            "a staged change is listed",
            [c.path for c in status.staged] == ["b.txt", "c renamed.txt"],
            str([c.path for c in status.staged]),
        )
        check("a staged change is marked staged", all(c.staged for c in status.staged))
        check(
            "a rename keeps its new path",
            any(c.path == "c renamed.txt" for c in status.staged),
            str([c.path for c in status.staged]),
        )
        check(
            "a path with a space survives intact",
            [c.path for c in status.untracked] == ["new file with space.txt"],
            str([c.path for c in status.untracked]),
        )
        check(
            "an unstaged change is not marked staged",
            all(not c.staged for c in status.unstaged),
        )
        check("the tree is no longer clean", not status.clean)
        check("the change count covers every group", len(status.changes) == 4, str(status.changes))

    # --- the parser alone, on output shaped like the real thing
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
    check(
        "ahead and behind are parsed",
        (status.ahead, status.behind) == (2, 1),
        f"{status.ahead}/{status.behind}",
    )
    check("the upstream is parsed", status.upstream == "origin/main", status.upstream)
    check(
        "a rename consumes its original path",
        [c.path for c in status.staged] == ["b.txt", "c renamed.txt"],
        str([c.path for c in status.staged]),
    )
    check(
        "the untracked path after a rename is not eaten",
        [c.path for c in status.untracked] == ["new file with space.txt"],
        str([c.path for c in status.untracked]),
    )
    check(
        "a conflict is its own group",
        [c.path for c in status.conflicted] == ["conflict.txt"],
        str([c.path for c in status.conflicted]),
    )

    detached = parse_status("# branch.oid abc\0# branch.head (detached)\0")
    check("a detached HEAD is recognised", detached.detached)
    check("a detached HEAD has no branch name", detached.branch == "", detached.branch)


# ----------------------------------------------------------------------- log
def test_log() -> None:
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
        check(
            "a commit carries its subject",
            commits[0].subject == "first commit",
            commits[0].subject,
        )
        check("a commit carries its author", commits[0].author == "Test", commits[0].author)
        check("a commit carries a date", "T" in commits[0].date, commits[0].date)

        (root / "d.txt").write_text("four\n", encoding="utf-8")
        _git(root, "add", ".")
        _git(root, "commit", "-q", "-m", "second\n\nwith a body")
        commits = repo.log(10)
        check("newest comes first", commits[0].subject == "second", commits[0].subject)
        check(
            "a body does not become the subject",
            "\n" not in commits[0].subject,
            commits[0].subject,
        )
        check("the limit is honoured", len(repo.log(1)) == 1, str(len(repo.log(1))))

        # --- unborn HEAD is an empty history, not a failure
        empty = Path(tmp) / "empty"
        empty.mkdir()
        _git(empty, "init", "-q", "-b", "main")
        check(
            "a repository with no commits has an empty log",
            GitRepo(empty, git).log(10) == [],
        )

        check(
            "a repository with no remote has no remotes",
            repo.remotes() == {},
            str(repo.remotes()),
        )
        check(
            "a repository with no upstream reports none",
            repo.upstream() == "",
            repo.upstream(),
        )

    parsed = parse_log(
        "abc123\x1fAda\x1f2026-01-01T00:00:00+00:00\x1fFirst\x1e"
        "def456\x1fAda\x1f2026-01-02T00:00:00+00:00\x1fSecond\x1e"
    )
    check("the log parser reads two commits", len(parsed) == 2, str(len(parsed)))
    check(
        "the log parser keeps order",
        [c.sha for c in parsed] == ["abc123", "def456"],
        str([c.sha for c in parsed]),
    )
    check("an empty log parses to nothing", parse_log("") == [])


# ---------------------------------------------------------------------- sync
def test_sync() -> None:
    """Pull and push against a bare repository on local disk - no network."""
    from app.core.git import Git, GitRepo, NoUpstream

    git = Git.locate()
    if git is None:
        return

    with tempfile.TemporaryDirectory() as tmp:
        remote = Path(tmp) / "remote.git"
        # -b main matters: a bare repository otherwise advertises refs/heads/master,
        # which does not exist, and a clone of it checks out nothing at all.
        _git(Path(tmp), "init", "--bare", "-q", "-b", "main", str(remote))

        root = Path(tmp) / "work"
        root.mkdir()
        _make_repo(root)
        repo = GitRepo(root, git)
        _git(root, "remote", "add", "origin", str(remote))

        # --- first push sets the upstream
        check("a branch starts with no upstream", repo.status().upstream == "")
        try:
            repo.pull()
        except NoUpstream:
            check("pulling with no upstream says so", True)
        else:
            check("pulling with no upstream says so", False)

        repo.push()
        check(
            "the first push sets an upstream",
            repo.status().upstream == "origin/main",
            repo.status().upstream,
        )
        check(
            "the remote received the branch",
            "main" in _git(remote, "branch", "--list").stdout,
            _git(remote, "branch", "--list").stdout,
        )

        # --- a local commit makes the branch ahead
        (root / "e.txt").write_text("five\n", encoding="utf-8")
        _git(root, "add", ".")
        _git(root, "commit", "-q", "-m", "local work")
        check("a local commit shows as ahead", repo.status().ahead == 1, str(repo.status().ahead))

        repo.push()
        check("pushing clears the ahead count", repo.status().ahead == 0, str(repo.status().ahead))

        # --- a second clone pushes a commit that the first must pull
        other = Path(tmp) / "other"
        _git(Path(tmp), "clone", "-q", str(remote), str(other))
        _git(other, "config", "user.email", "t@example.invalid")
        _git(other, "config", "user.name", "T")
        (other / "e.txt").write_text("six\n", encoding="utf-8")
        _git(other, "add", ".")
        _git(other, "commit", "-q", "-m", "from elsewhere")
        _git(other, "push", "-q")

        _git(root, "fetch", "-q")
        check(
            "a remote commit shows as behind",
            repo.status().behind == 1,
            str(repo.status().behind),
        )

        output = repo.pull()
        check("pulling a fast-forward succeeds", isinstance(output, str))
        check(
            "the pulled file arrived",
            (root / "e.txt").read_text(encoding="utf-8") == "six\n",
            (root / "e.txt").read_text(encoding="utf-8"),
        )
        check(
            "pulling clears the behind count",
            repo.status().behind == 0,
            str(repo.status().behind),
        )

        # --- pull refuses to invent a merge commit
        (root / "f.txt").write_text("local\n", encoding="utf-8")
        _git(root, "add", ".")
        _git(root, "commit", "-q", "-m", "diverging local")
        (other / "f.txt").write_text("remote\n", encoding="utf-8")
        _git(other, "add", ".")
        _git(other, "commit", "-q", "-m", "diverging remote")
        _git(other, "push", "-q")
        _git(root, "fetch", "-q")

        before = _git(root, "rev-parse", "HEAD").stdout.strip()
        try:
            repo.pull()
        except Exception as exc:  # noqa: BLE001
            check("a diverged pull is refused", True)
            check(
                "the refusal is git's own message",
                "fast-forward" in str(exc).lower() or "diverg" in str(exc).lower(),
                str(exc)[:120],
            )
        else:
            check("a diverged pull is refused", False)
        after = _git(root, "rev-parse", "HEAD").stdout.strip()
        check(
            "a refused pull leaves HEAD alone",
            before == after,
            f"{before[:7]} -> {after[:7]}",
        )

        # --- detached HEAD is refused with a sentence, not a git dump
        _git(root, "checkout", "-q", "--detach", "HEAD")
        detached = GitRepo(root, git)
        check("a detached HEAD is reported as detached", detached.status().detached)
        try:
            detached.push()
        except Exception as exc:  # noqa: BLE001
            check(
                "pushing from a detached HEAD is refused",
                "detached" in str(exc).lower(),
                str(exc)[:120],
            )
        else:
            check("pushing from a detached HEAD is refused", False)
        try:
            detached.pull()
        except Exception as exc:  # noqa: BLE001
            check(
                "pulling into a detached HEAD is refused",
                "detached" in str(exc).lower(),
                str(exc)[:120],
            )
        else:
            check("pulling into a detached HEAD is refused", False)


# --------------------------------------------------------------------- clone
def test_clone() -> None:
    from app.core.git import Git, GitError, GitRepo, check_clone_source

    # --- a source that can run something, or read the disk, is refused
    for hostile in [
        "ext::sh -c touch% /tmp/pwned",
        "ext::git-upload-pack /tmp/x",
        "file:///C:/Windows/win.ini",
        "ssh://git@github.com/o/r.git",
        "ftp://example.invalid/r.git",
    ]:
        label = hostile.split(":", 1)[0]
        try:
            check_clone_source(hostile)
        except GitError:
            check(f"a hostile clone source is refused: {label}://", True)
        else:
            check(f"a hostile clone source is refused: {label}://", False)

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
        check(
            "clone returns a repository at the destination",
            cloned.is_repo() and cloned.path == target,
        )
        check(
            "clone did not create a remote with a token in it",
            "ghp_" not in (target / ".git" / "config").read_text(encoding="utf-8"),
        )


# ----------------------------------------------------------- authentication
def test_authentication() -> None:
    """The pair that reaches the server is x-access-token:<the token>.

    A local server stands in for GitHub: it demands basic authentication and
    records what it was sent. Asserting against a real host would only prove
    that a wrong credential was rejected, which is not the same claim.
    """
    import base64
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
                user, _, password = decoded.partition(":")
                seen["user"] = user
                seen["password"] = password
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
        except Exception:  # noqa: BLE001
            # The fake server speaks HTTP, not the git protocol, so the command
            # fails after authenticating. Reaching that point is the proof.
            pass
        finally:
            git_module.subprocess.run = real_run
    finally:
        server.shutdown()

    check("the server received a credential", "user" in seen)
    check(
        "the username is x-access-token, not the token",
        seen.get("user") == "x-access-token",
        str(seen.get("user")),
    )
    check("the password is the token", seen.get("password") == token, "mismatch")
    check(
        "the token is absent from the arguments",
        token not in " ".join(captured.get("command", [])),
        str(captured.get("command"))[:160],
    )
    check(
        "the token travels in the child environment",
        captured.get("env", {}).get(TOKEN_ENV) == token,
    )


# ------------------------------------------------------------------- the API
def test_repo_summary_clone_url() -> None:
    from app.core.github_api import RepoSummary

    summary = RepoSummary.from_api(
        {
            "full_name": "octocat/Hello-World",
            "clone_url": "https://github.example.com/octocat/Hello-World.git",
            "html_url": "https://github.example.com/octocat/Hello-World",
        }
    )
    check(
        "a repository carries its clone address",
        summary.clone_url == "https://github.example.com/octocat/Hello-World.git",
        summary.clone_url,
    )
    check(
        "a missing clone address is empty, not a guess",
        RepoSummary.from_api({"full_name": "o/r"}).clone_url == "",
    )


def main() -> int:
    test_workspace()
    test_git_service()
    test_status()
    test_log()
    test_sync()
    test_clone()
    test_authentication()
    test_repo_summary_clone_url()

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        for name in FAILED:
            print("  failed:", name)
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
