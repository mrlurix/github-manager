# Local Git Workspace — wave 1 design

Date: 2026-10-22
Status: approved in conversation, written down here
Supersedes: nothing

## The problem

GitHub Manager talks to the GitHub REST API and nothing else. It never runs
`git`. The only `subprocess` call in the application opens a file in the
operating system's default handler.

That makes the app a slower, plainer mirror of github.com. A developer cannot
clone a repository, see a working tree, pull, push, or find out whether their
local branch is ahead of the remote — all from inside the tool that is
supposed to manage their GitHub work. Every one of those requires leaving the
app and opening a terminal.

The user asked for the whole of GitHub in the app. That is roughly twenty
independent subsystems and cannot be one piece of work. This document covers
the first wave only, chosen because it is the wave that makes the application
a *desktop* client rather than a web page in a window:

- **Wave 1 — local workspace: read and sync.** A git layer, a workspace
  registry, and a "Local" tab showing status, log, pull and push.
- **Wave 2 — local editing.** File tree from the working tree, editing,
  diff, stage, commit, push a new commit.
- **Wave 3 — pull requests.** PR detail, diff review, inline comments, merge,
  reviewers, per-PR checks. The largest gap on the web side.
- **Wave 4 — Actions, search, notifications.** Run history and logs, global
  search, the notification inbox.

Each wave is its own spec, plan and implementation cycle.

## Decisions

These were settled with the user before this document was written.

| Decision | Choice | Why |
|---|---|---|
| Direction | Local git first, web surface second | Without a local clone the app is only a slower github.com. |
| How git is reached | Run the `git` installed on the system | It is on every developer machine, and real git handles worktrees, submodules, LFS and sparse checkout correctly — libgit2 and dulwich both have gaps that would surface as bugs. Keeps the exe at its current size and the one-file promise intact. |
| Workspace model | Attach an existing clone, or clone into the app's own folder | One internal representation (a working tree), two ways to obtain it. The user is never forced to keep a second copy of every repository, and someone with no local clone is not excluded. |
| Wave 1 scope | Read and sync only | The plumbing — invoking git correctly, path handling, mapping errors, Windows quirks — is the risky part. Getting it right makes wave 2 cheap. |

## What wave 1 is not

Stated explicitly so nobody reads it into the design:

- No file editing. No diff. No stage, no commit, no amend.
- No push of a commit made in the app. Wave 1 pushes what is already in the
  local branch.
- No branch creation, merge, rebase, cherry-pick or tag management locally.
  The API already covers branches and tags.
- No submodule, LFS, sparse-checkout or worktree handling beyond what git
  itself does when it runs.
- No background polling. Status is read when the tab opens and when the user
  asks for it.

## Architecture

Three new modules. All the git logic is Qt-free, so it can be tested without
a running application — the same rule `app/core/github_api.py` already
follows.

```
app/core/git.py          running git, parsing its output, structured errors
app/core/workspace.py    the registry: which repository is at which path
app/ui/pages/repo_local.py   the "Local" tab
```

Nothing else changes. The API client, the pages and the settings file keep
working exactly as they do.

### `app/core/git.py`

```python
class GitError(Exception):
    """A git command that did not succeed.

    Carries the exit code and git's own stderr, because git explains these
    failures better than we can: "Updates were rejected because the remote
    contains work that you do not have locally" is not worth paraphrasing.
    """
    def __init__(self, message, *, command=(), returncode=None, stderr=""): ...

@dataclass
class FileChange:
    path: str
    status: str        # "M", "A", "D", "R", "U", "?"
    staged: bool

@dataclass
class GitStatus:
    branch: str
    upstream: str
    ahead: int
    behind: int
    detached: bool
    staged: list[FileChange]
    unstaged: list[FileChange]
    untracked: list[FileChange]
    conflicted: list[FileChange]

    @property
    def clean(self) -> bool: ...

@dataclass
class Commit:
    sha: str
    author: str
    date: str
    subject: str

    @property
    def short(self) -> str: return self.sha[:7]

class Git:
    """A git executable on this machine."""
    @staticmethod
    def locate() -> Path | None: ...     # None when git is not installed
    @staticmethod
    def version() -> str: ...
    def run(self, args, cwd=None, *, timeout=120, env=None) -> str: ...
        # raises GitError on a non-zero exit; returns stdout on success

class GitRepo:
    """A working tree on disk."""
    def __init__(self, path: Path, git: Git | None = None): ...
    def is_repo(self) -> bool: ...
    def status(self) -> GitStatus: ...
    def log(self, limit: int = 50) -> list[Commit]: ...
    def remotes(self) -> dict[str, str]: ...
    def pull(self) -> str: ...
    def push(self) -> str: ...
```

`Git.locate()` resolves `git` through `PATH` and returns the absolute path, or
`None`. The UI asks for it once at startup and shows the "git is not
installed" state if it is absent, rather than failing later inside a worker
with a stack trace.

### Output formats, and why these ones

**Status** — `git status --porcelain=v2 --branch -z`

The `-z` matters. Without it git quotes paths that contain spaces, quotes or
non-ASCII characters, and the quoting has to be undone by hand. With `-z` the
paths arrive raw, NUL-separated.

```
# branch.oid 05cdb94452c67bc3d3c194bb9dccd859ea92c55b
# branch.head main
# branch.upstream origin/main
# branch.ab +2 -1
1 .M N... 100644 100644 100644 41b896b5… 41b896b5… README.md
2 R. N... 100644 100644 100644 41b896b5… 41b896b5… new name.txt\0old name.txt
u UU N... 100644 100644 100644 100644 aaa… bbb… ccc… conflict.txt
? untracked.txt
```

Type `1` is an ordinary change, `2` a rename or copy (its original path
follows after a NUL), `u` an unmerged path, `?` untracked.

**Log** — `git log -N --pretty=format:%H%x1f%an%x1f%aI%x1f%s%x1e`

Records are separated by `\x1e` and fields by `\x1f`. A commit subject can
contain a newline, and a record separator that cannot appear in a subject is
what keeps one commit's subject from being read as the next commit.

### Authentication

The token must not end up in the process arguments, where any process on the
machine can read it, and must not end up in `.git/config`, where it sits on
disk. It is supplied as an environment variable to the child process only, and
git is given a credential helper that names the variable rather than the
value:

```
git -c credential.helper= \
    -c "credential.helper=!f() { echo username=x-access-token; echo password=$GHM_GIT_TOKEN; }; f" \
    <command>
```

The empty `credential.helper=` first clears the list, so a user's own
credential helper — which might open a GUI prompt — is not consulted.

Three things about this were established by experiment, not by reading
documentation, and each one would have broken the implementation:

1. **Windows git cannot spawn a `.py` file.** `GIT_ASKPASS` pointing at a
   Python script fails with "Exec format error". The credential helper
   approach has no script file at all and behaves identically on both
   platforms, because git runs `!` helpers through the shell it already ships.
2. **In a credential helper, `$1` is the action** (`get`, `store`, `erase`),
   not the prompt git asked. A helper cannot branch on what was asked for.
3. **GitHub rejects a personal access token sent as the username.** The
   username has to be `x-access-token` and the password the token. A helper
   is the only one of the two mechanisms that can say two different things,
   which is exactly what is needed here.

Verified against a local HTTP server that demands basic authentication and
prints the `Authorization` header it received: the pair that went on the wire
was `x-access-token:<the token>`.

**Not yet verified:** that GitHub itself accepts this combination for a real
personal access token. The mechanism is proven; GitHub's acceptance of it
needs one push or pull with a real token before this ships. See Risks.

### The workspace registry

`Settings.local_repos: dict[str, str]` maps `"owner/name"` to an absolute
path. It is stored in `settings.json` alongside everything else, and needs
its own coercion in `Settings.from_dict`, in the same way `readme_sections`
already has one.

"Attach" and "clone" are the same operation on this registry. Attaching
writes the path the user chose; cloning writes the path it created. Nothing
else in the application needs to know which of the two happened.

The default clone destination is `data/repos/<owner>/<name>`, inside the
application's data folder, so a portable install keeps its clones with it.

**Clones are full, not shallow.** A `--depth 1` clone cannot be pushed
safely, its history is truncated, and wave 2 needs real history to diff
against and to blame. The disk cost is accepted in exchange for a working
tree that behaves like one the user made themselves.

**The destination is configurable.** The default above is where a clone goes
unless the user has set somewhere else in the settings; the setting is
consulted at clone time only, and changing it never moves an existing
clone.

### The "Local" tab

A new tab in the repository page, alongside Files, Branches, Tags,
Collaborators and Webhooks.

**With no workspace for this repository:**

- A "Clone here" button, cloning into `data/repos/<owner>/<name>`.
- An "Attach existing folder" button, opening a directory picker and
  registering the chosen path.
- A line saying where a clone would go.

**With a workspace:**

- A status card: branch name, upstream, ahead, behind, and whether the
  working tree is clean. When the repository is on a detached HEAD — which
  happens after a checkout of a commit, and which a user may not notice has
  happened — the card says "detached HEAD" and names the commit, rather than
  showing an empty branch name. A branch that is not named is not a branch,
  and a push from a detached HEAD is refused by the server.
- A commit list, newest first, showing short SHA, subject, author and date.
- A "Pull" and a "Push" button, each disabled while a run is in progress and
  each reporting git's own output afterwards.

  **Pull** is `git pull --ff-only`. A merge commit created by a plain
  `git pull` would put the user in a merge state they did not ask for and
  did not see, in a tool whose point is that it shows what it is about to
  do. A pull that cannot fast-forward says so and leaves the tree alone.

  **Push** goes to the branch's own upstream when it has one, and to
  `origin` otherwise. `git push` with no arguments does the same thing, and
  using it means the user has not got a surprise remote.
- A list of changed files, grouped into staged, unstaged, untracked and
  conflicted. Read-only in this wave: the list tells the user what is
  different, and wave 2 is where they act on it.
- A "Detach" action, which forgets the path. It does not delete anything on
  disk, and it says so before doing it.

### Error handling

Every failure surfaces git's own message. The table below is what the
application adds on top.

| Situation | What the user sees |
|---|---|
| git is not installed | A short explanation and a way to reach the installation instructions. Not a stack trace, and not the first thing they see. |
| The attached path is not a git repository | "This folder is not a git repository", with the two choices that would fix it. |
| Push rejected | Git's stderr, unmodified. This covers branch protection and missing permissions, both of which git explains better than we can. |
| Pull produced conflicts | The conflict is reported as a state, not as an error. The status card then lists the conflicted paths. |
| The remote is unreachable | "Could not reach GitHub", with the underlying reason underneath. |
| The local branch has no upstream | "This branch has no upstream yet", because that is a different problem from a rejected push and needs a different fix. |

### Testing

`tests/git_test.py`, a new suite, registered in `tests/run_all_tests.py`.

- **No network.** A real repository is created in a temporary directory with
  `git init`, one commit is made, and status, log and the change listing are
  asserted against it. This is how the parsing was validated while designing
  it, and it is the test that will catch a change in git's output format.
- **Authentication.** A local HTTP server that demands basic authentication
  and records the header. The test asserts the pair on the wire is
  `x-access-token:<the token>`, and that the token appears in neither the
  command line nor `.git/config`.
- **Parsing.** The porcelain-v2 and log formats are asserted directly, so a
  format change fails in a test rather than in the panel.
- **Paths.** A repository whose path contains a space and a non-ASCII
  character, because the application's own data folder can contain one.
- **UI.** The tab opens, shows a status, and detach clears the registry entry.

## Risks

1. **GitHub's acceptance of the credential pair is unverified.** The
   mechanism is proven against a local server; GitHub's own response to a
   real token is not. Needs one push or pull with a real token before this
   ships, and the release notes should say so until it is done.
2. **Non-ASCII paths on Windows.** The application's own data folder can
   contain a non-ASCII name, and git's handling of such paths on Windows has
   historically been uneven. There is a test for it; if it fails, the
   fallback is to pass `-c core.quotepath=false` and decode the output
   explicitly.
3. **The first push of a branch has no upstream.** `git push` fails
   differently when the branch does not exist on the remote, and the message
   should say which case it is.
4. **Branch protection is invisible to the API client.** A push that the
   server rejects shows git's message; the application does not know in
   advance that the branch is protected.
