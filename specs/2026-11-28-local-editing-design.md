# Local Editing — wave 2 design

Date: 2026-11-28
Status: approved in conversation, written down here
Supersedes: nothing

## The problem

Wave 1 gave GitHub Manager a real working tree: clone or attach, read status
and log, pull and push. It deliberately stopped before editing. A user who wants
to change a file, inspect the diff, stage it and commit still has to leave the
app. That is the single largest remaining gap in the desktop workflow.

This design covers wave 2 only. It makes the Files tab work against either the
GitHub API or the attached working tree, and adds the git operations needed to
go from an edit to a local commit and push.

Earlier waves stay as they are. Wave 3 will cover pull requests, wave 4 Actions,
search and notifications, and wave 5 projects/issues/security/packages. Each
wave keeps its own spec, plan, tests and release.

## Decisions settled with the user

| Decision | Choice | Why |
|---|---|---|
| Where editing lives | A **Local** mode inside the existing Files tab | The user chose it over a new top-level page or a separate Local Workspace page. |
| No working tree attached | A card with **Set up in Local**, linking to the Local tab | Clone/attach stays implemented in exactly one place. |
| File size | No size cap for text files | The user chose it explicitly. Reads and writes still happen on a worker so the UI does not block. |
| Binary / unknown encoding | Read-only with a clear message | The app must not guess an encoding and silently rewrite bytes. |
| How git is reached | The installed `git`, through the existing `GitRepo` | Preserves wave 1's token handling, worktrees, submodules and configuration. |
| New dependency | None | Keeps the portable exe at its current size and behaviour. |

## What this wave is not

Stated explicitly so it is not read into the design:

- No merge, rebase, cherry-pick, conflict resolution or tag operations.
- No editing of binary files.
- No commits made through the GitHub API; the API path in Files keeps working
  exactly as it does today.
- No change to the GitHub-only AI scope lock.
- No background polling or automatic sync.
- No new top-level navigation page.

## Architecture

Two core modules and one UI page change.

```
app/core/local_files.py     new: root-confined, encoding-aware file I/O
app/core/git.py             extend GitRepo with local edit/sync operations
app/ui/pages/repo_admin.py  Files tab gains a GitHub/Local mode
```

`app/ui/pages/repo_local.py` keeps setup, status, sync and stash overview. It
does not become a second editor.

### `app/core/local_files.py`

A Qt-free module, following the rule used by the rest of `app.core`.

```python
class LocalFileError(ValueError): ...

@dataclass(frozen=True)
class LocalFile:
    path: str             # git-style, forward slashes, relative to the root
    size: int
    exists: bool
    binary: bool          # unknown encoding or NUL byte

@dataclass(frozen=True)
class TextDocument:
    path: str
    text: str
    encoding: str         # "utf-8-sig", "utf-8", "utf-16", ...
    digest: str           # sha256 of the bytes that were read

class LocalFiles:
    def __init__(self, root: Path, run_git: Callable[[list[str]], str]): ...
    def validate(self, path: str) -> Path: ...
    def list(self) -> list[LocalFile]: ...
    def read(self, path: str) -> TextDocument: ...
    def write(self, path: str, text: str, encoding: str, expected_digest: str) -> TextDocument: ...
    def delete(self, path: str, expected_digest: str) -> None: ...
    def stat(self, path: str) -> LocalFile: ...
```

`run_git` is injected by `GitRepo`; `local_files.py` does not import `git.py`,
so there is no circular dependency. `list()` uses
`git ls-files --cached --others --exclude-standard -z` so tracked files,
deleted files and untracked-but-not-ignored files all appear. Paths are kept as
git reports them, with `/` separators, and are never re-derived from a file
dialog.

`read()` raises `LocalFileError` for a binary file or an unsupported encoding;
the UI turns that into an explicit read-only state rather than showing mangled
bytes. Supported encodings are UTF-8, UTF-8 with BOM, UTF-16 LE and UTF-16 BE
when a BOM identifies them. The detected encoding is returned and reused on
write, so a UTF-16 file stays UTF-16.

`write()` writes to a temporary file in the same directory, flushes and closes
it, then replaces the target with `os.replace`. Before replacing it compares
the current file's digest with `expected_digest`; if they differ, the file was
changed outside the app and the write is refused. A refused write never
overwrites external work. `delete()` uses the same check. An empty
`expected_digest` skips the check only for an explicitly confirmed untracked
file deletion, where there is no editor snapshot to compare against.

Path safety is a property of this module, not of each caller:

- `path` must be relative; absolute paths, drive letters and `..` are refused.
- The resolved path must be inside the resolved root, checked with
  `Path.is_relative_to`.
- Symlinks that resolve outside the root are refused.
- Anything under `.git/` is refused.
- NUL bytes in a path are refused before any filesystem call.

### `app/core/git.py` additions on `GitRepo`

All new operations go through `Git.run`, with the same token environment,
timeouts and `CREATE_NO_WINDOW` handling as wave 1.

```python
def files(self) -> list[LocalFile]           # delegates to LocalFiles
def read_file(self, path: str) -> TextDocument
def write_file(self, path: str, text: str, encoding: str, expected_digest: str) -> TextDocument
def diff(self, path: str = "", *, staged: bool = False) -> str
def stage(self, paths: list[str]) -> str
def unstage(self, paths: list[str]) -> str
def discard(self, path: str) -> str
def commit(self, message: str, *, amend: bool = False) -> str
def branches(self) -> tuple[str, list[str]]  # current, all local names
def create_branch(self, name: str) -> str
def checkout(self, name: str) -> str
def stash(self, message: str = "") -> str
def stashes(self) -> list[str]
def stash_pop(self, index: int = 0) -> str
def stash_drop(self, index: int = 0) -> str
def fetch(self) -> str
```

Details that matter:

- `diff` uses `--no-ext-diff --no-textconv`, so a user's external diff tool or
  text converter cannot run behind the UI. A path is passed after `--` and must
  already have passed `LocalFiles` validation.
- An empty path means the whole working tree; `staged=True` uses `--cached`.
- `stage` uses `git add -- <paths>`; `unstage` uses
  `git restore --staged -- <paths>`.
- `discard` uses `git restore -- <path>` for tracked files. For an untracked
  file it deletes the file through `LocalFiles` only after the UI confirms.
- `commit` uses `git commit -m` with `--amend` only when asked. It never passes
  the message through a shell. An empty message is refused before git runs.
- `branches` uses `git branch --format`, with the current branch from status so
  a detached HEAD is named rather than blank.
- `checkout` refuses to run when status is not clean; the UI offers Stash first.
- `stash`, `stash_pop` and `stash_drop` use `git stash push`, `apply` plus
  `drop`, and `drop` respectively. `pop` is implemented as apply-then-drop so a
  failed apply cannot lose the stash.
- `fetch` runs `git fetch --prune`; it updates remote-tracking refs but never
  touches the working tree. Pull remains wave 1's `--ff-only --no-rebase`.

### Files tab UI

The Files tab keeps its repository picker, filter and splitter. A mode selector
at the top switches the whole tab between **GitHub** and **Local**.

GitHub mode is the current implementation unchanged: the same API tree, the
same read-only detail pane, Upload and Refresh.

Local mode uses the same tree and detail widgets but a separate model and
loader:

- Filter works on local paths.
- Selecting a file loads it through a worker. A text file is editable; a binary
  or unsupported file shows a message and stays read-only.
- Toolbar: Refresh, Save, Diff, Stage, Unstage, Discard.
- A Diff toggle shows git's own output in the detail pane, read-only.
- A commit row holds the message, Commit, Amend and "Push after commit".
- A branch row holds the current branch, a picker to switch, a name field to
  create, and Stash / Pop / Drop actions.
- When no working tree is attached, the whole local view is replaced by the
  **Set up in Local** card.

An unsaved edit is never silently discarded. Switching file, branch,
repository, mode or tab with a dirty editor asks whether to save or discard.
The confirmation uses the existing `confirm()` dialog.

Destructive actions are confirmed: Discard, Amend, branch switch with local
changes, stash drop, and deleting an untracked file. Commit and stage are not
destructive and need no confirmation beyond what the button says.

### Local tab changes

The Local tab stays the overview and sync surface. It gains:

- a Fetch button beside Pull and Push;
- a stash count in the status card;
- no editor and no second copy of the file tree.

This keeps setup and sync in one place and editing in Files, as chosen.

## Error handling

- A git failure is reported with git's own stderr, as in wave 1.
- A write refused because the file changed externally says so and offers Reload.
- A path safety failure names the rule that was broken, not a raw stack trace.
- A missing working tree, a detached HEAD and a branch with no upstream keep
  their wave 1 wording.
- Every worker error passes through the existing redaction before display.

## Testing

A new standalone suite, `tests/local_edit_test.py`, registered in
`tests/run_all_tests.py`, using real temporary repositories and the same
`check()`/PASSED/FAILED convention as `git_test.py`.

Core coverage:

- `ls-files` listing includes tracked, deleted and untracked paths.
- Diff for staged, unstaged, new and deleted files.
- Stage, unstage and discard of tracked and untracked paths.
- Commit and amend produce the expected log.
- Branch create and switch; switching with a dirty tree is refused.
- Stash, pop and drop; a failed pop keeps the stash.
- Fetch updates ahead/behind without changing files.
- UTF-8, UTF-8 BOM and UTF-16 round-trip with their encoding preserved.
- Binary and NUL-containing files are refused as text.
- `..`, absolute paths, `.git` paths and escaping symlinks are refused.
- A write against a stale digest is refused and the original bytes survive.
- The token still never reaches arguments or `.git/config`.

UI coverage, added to `tests/repo_admin_test.py`:

- Files tab has GitHub/Local mode and starts in GitHub mode.
- No attached tree shows the setup card with the Local-tab link.
- Local mode builds its tree from a real working tree.
- Selecting a text file loads it into the editor.
- Save, Stage, Unstage, Commit and Fetch work through real workers.
- Dirty-editor guard asks before switching files.
- Existing remote Files assertions remain green.

After implementation: rebuild docs, run every site verifier, run all suites,
build the exe with version `1.9.0`, publish the release and deploy the site.

## Risks

- `git stash pop` can create conflicts. It is implemented as apply-then-drop so
  a failed apply leaves the stash intact, and the UI reports git's output.
- Writing a large text file uses memory proportional to the file. The user
  accepted no size cap; the work stays off the UI thread.
- The Files tab is already long. The Local mode must not add controls to
  GitHub mode, or responsive layout tests will regress.
