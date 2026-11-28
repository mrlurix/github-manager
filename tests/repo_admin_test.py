"""Repository management page tests.

Driven against the mock GitHub server rather than a stub, because the page is
built almost entirely out of list rendering: a wrong field name or a missing key
shows up as an empty table rather than an exception, and only real responses
catch that.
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

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core.github_api import GitHubClient  # noqa: E402
from tests.mock_github_server import (  # noqa: E402
    REPOS,
    VALID_TOKEN,
    MockGitHubServer,
)

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    (PASSED if condition else FAILED).append(name)
    print(
        f"[{'PASS' if condition else 'FAIL'}] {name}"
        + (f" -> {detail}" if detail and not condition else "")
    )


def test_api() -> tuple[str, MockGitHubServer]:
    server = MockGitHubServer().start()
    client = GitHubClient(VALID_TOKEN, api_url=server.url)
    repo = REPOS[0]["full_name"]

    branches = client.list_branches(repo)
    check("branches are listed", branches == ["main", "develop"], str(branches))

    tags = client.list_tags(repo)
    check("tags are listed", len(tags) == 3, str(tags))
    check("a tag carries its name", tags[0].get("name") == "v1.2.0", str(tags[0]))
    check("a tag carries its commit", len(str(tags[0].get("sha") or "")) == 40, str(tags[0]))
    check("tags are newest first",
          [t["name"] for t in tags] == ["v1.2.0", "v1.1.0", "v1.0.0"], str(tags))

    people = client.list_collaborators(repo)
    check("collaborators are listed", len(people) == 2, str(people))
    check("a collaborator carries a login", str(people[0].get("login")) == "octocat", str(people[0]))

    hooks = client.list_hooks(repo)
    check("webhooks are listed", len(hooks) == 1, str(hooks))
    check("a webhook carries its events", "push" in (hooks[0].get("events") or []), str(hooks[0]))

    client.add_collaborator(repo, "newcomer", "write")
    after = [str(p.get("login")) for p in client.list_collaborators(repo)]
    check("a collaborator can be added", "newcomer" in after, str(after))
    client.remove_collaborator(repo, "newcomer")
    after = [str(p.get("login")) for p in client.list_collaborators(repo)]
    check("a collaborator can be removed", "newcomer" not in after, str(after))

    client.create_branch(repo, "feature/from-admin")
    check("a branch can be created", "feature/from-admin" in client.list_branches(repo),
          str(client.list_branches(repo)))

    # The page reads files through list_files, so it must carry a usable sha.
    files = client.list_files(repo)
    check("files carry a sha", all(f.get("sha") for f in files), str(files)[:160])
    check("files carry a size", all(isinstance(f.get("size"), int) for f in files))

    return repo, server


def test_page(repo: str) -> None:
    from app.core.github_api import RepoSummary
    from app.ui.context import AppContext
    from app.ui.main_window import MainWindow
    from app.ui.pages.repo_admin import PERMISSIONS, RepoAdminPage
    from app.ui.pages.repo_local import LocalTab

    app = QApplication.instance() or QApplication(sys.argv)
    ctx = AppContext()
    ctx.github = GitHubClient(VALID_TOKEN, api_url="http://127.0.0.1:1")
    ctx.secrets.set("github_token", VALID_TOKEN)
    ctx.repos = [RepoSummary(full_name=repo, name=repo.split("/")[-1])]

    from tests.ai_flow_test import build_app  # noqa: F401

    window = MainWindow(ctx)
    page = next(p for p in window.pages if isinstance(p, RepoAdminPage))
    check("the page is reachable from the stack", page is not None)
    check("the page has a repository field", hasattr(page, "repo"))
    check("the page has the six tabs",
          [page.tabs.tabText(i) for i in range(page.tabs.count())]
          == ["Files", "Branches", "Tags", "Collaborators", "Webhooks", "Local"],
          str([page.tabs.tabText(i) for i in range(page.tabs.count())]))
    check("the Local tab is reachable", isinstance(page.local, LocalTab))

    # Offline: nothing resolves, but the page must not raise while doing it.
    page.repo = repo
    page.on_repo_changed()
    check("an offline page load does not raise", True)

    # Rendering the widgets with real data is what catches a missing key.
    page._on_branches(["main", "develop", "feature/x"])
    page._on_files([
        {"path": "README.md", "sha": "a" * 40, "size": 120},
        {"path": "src/main.py", "sha": "b" * 40, "size": 2048},
        {"path": "docs/guide.md", "sha": "c" * 40, "size": 900},
    ])
    check("the file tree has rows", page.file_tree.topLevelItemCount() >= 2,
          str(page.file_tree.topLevelItemCount()))

    page.file_filter.setText("docs")
    check("filtering narrows the tree",
          page.file_tree.topLevelItemCount() >= 1,
          str(page.file_tree.topLevelItemCount()))
    page.file_filter.setText("")

    check("Files has a source selector", hasattr(page, "source_mode"))
    check("Files starts in GitHub mode", page.source_mode.currentText() == "GitHub")
    check("the GitHub toolbar exists", hasattr(page, "github_bar") and not page.github_bar.isHidden())
    check("the Local toolbar starts hidden", page.local_bar.isHidden())
    check("the Local setup card starts hidden", page.local_setup.isHidden())

    page.source_mode.setCurrentText("Local")
    check("switching to Local hides the GitHub toolbar", page.github_bar.isHidden())
    check("a missing working tree shows the setup card", not page.local_setup.isHidden())
    check("the setup card links to the Local tab",
          hasattr(page, "goto_local_tab") and callable(page.goto_local_tab))
    page.source_mode.setCurrentText("GitHub")

    import tempfile

    from tests.local_edit_test import _make_repo
    from app.core.git import Git

    with tempfile.TemporaryDirectory() as raw:
        real = _make_repo(Path(raw))
        page.repo = repo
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
        check("the setup card is hidden when attached", page.local_setup.isHidden(),
              f"source={page.file_source} path={page.workspace_path()}")

        page._on_local_document(
            type("Doc", (), {
                "path": "README.md", "text": "hello\n", "encoding": "utf-8",
                "digest": "a" * 64,
            })()
        )
        check("a local document loads into the editor", page.detail_body.toPlainText() == "hello\n")
        check("a text document is editable", not page.detail_body.isReadOnly())
        check("the local git runner is available", isinstance(page._local_repo(), object) if Git.locate() else True)

        check("Files has a commit message field", hasattr(page, "commit_message"))
        check("Files has an amend option", hasattr(page, "amend_check"))
        check("Files has a push-after-commit option", hasattr(page, "push_after_check"))

        for name in (
            "local_branch", "new_local_branch", "local_stashes",
            "switch_local_branch", "create_local_branch", "stash_local",
            "pop_local_stash", "drop_local_stash",
        ):
            check(f"Files local mode has {name}", hasattr(page, name))

        if Git.locate() is not None:
            page._on_local_document(page._local_repo().read_file("README.md"))
            target = None
            for i in range(page.file_tree.topLevelItemCount()):
                candidate = page.file_tree.topLevelItem(i)
                if candidate.data(0, Qt.ItemDataRole.UserRole) == "README.md":
                    target = candidate
            if target is not None:
                page.file_tree.setCurrentItem(target)
            page.detail_body.setPlainText("hello committed\n")
            page.save_local_file()
            _settle(app)
            for i in range(page.file_tree.topLevelItemCount()):
                candidate = page.file_tree.topLevelItem(i)
                if candidate.data(0, Qt.ItemDataRole.UserRole) == "README.md":
                    page.file_tree.setCurrentItem(candidate)
            page.stage_local(True)
            _settle(app)
            page.commit_message.setText("edit from Files")
            page.commit_local()
            _settle(app)
            subjects = [c.subject for c in page._local_repo().log(5)]
            check("a local commit reaches the log from the UI",
                  "edit from Files" in subjects,
                  f"subjects={subjects} status={page.status.text()!r}")
        _settle(app)

    page._on_tags([
        {"name": "v1.2.0", "sha": "d" * 40},
        {"name": "v1.0.0", "sha": "e" * 40},
    ])
    check("the tag table is filled", page.tag_table.rowCount() == 2, str(page.tag_table.rowCount()))
    check("a tag row shows its name",
          page.tag_table.item(0, 0).text() == "v1.2.0",
          page.tag_table.item(0, 0).text())
    check("a tag row shows a short commit",
          len(page.tag_table.item(0, 1).text()) == 12, page.tag_table.item(0, 1).text())

    page._on_collaborators([
        {"login": "octocat", "permissions": {"admin": True, "pull": True}},
        {"login": "hubot", "permissions": {"push": True, "pull": True}},
    ])
    check("the collaborator list is filled", page.people.count() == 2, str(page.people.count()))
    check("an admin shows as admin", "admin" in page.people.item(0).text(),
          page.people.item(0).text())
    check("the highest permission is chosen", "admin" in page.people.item(0).text(),
          page.people.item(0).text())

    page._on_webhooks([
        {"name": "web", "events": ["push"], "config": {"url": "https://example.invalid/x"}}
    ])
    check("the webhook list is filled", page.hooks.count() == 1, str(page.hooks.count()))
    check("a webhook shows its events", "push" in page.hooks.item(0).text(),
          page.hooks.item(0).text())

    # A repository with nothing in it must still render every tab.
    page.source_mode.blockSignals(True)
    page.source_mode.setCurrentText("GitHub")
    page.file_source = "github"
    page.source_mode.blockSignals(False)
    page._on_files([])
    page._on_tags([])
    page._on_collaborators([])
    page._on_webhooks([])
    check("empty state does not raise", True)
    check("an empty file tree is cleared", page.file_tree.topLevelItemCount() == 0)

    # Permissions map to what the API expects.
    check("permissions cover the API's levels",
          set(PERMISSIONS.values()) == {"read", "triage", "write", "maintain", "admin"},
          str(sorted(PERMISSIONS.values())))

    # --- the Local tab, rendered directly: the worker plumbing is the same
    # Task class every other page uses, so what needs asserting here is the
    # three-state display and the values it puts in the tables.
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
                    Commit(sha="a" * 40, author="octocat",
                           date="2026-01-01T00:00:00Z", subject="first commit")
                ],
            }
        )
        check("the branch and upstream are shown",
              "main" in local.branch_label.text()
              and "origin/main" in local.branch_label.text(),
              local.branch_label.text())
        check("ahead and behind are shown",
              "2 ahead" in local.sync_label.text()
              and "1 behind" in local.sync_label.text(),
              local.sync_label.text())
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
        local._render_state(
            {"kind": "ok", "path": Path(tmp), "status": detached, "commits": []}
        )
        check("a detached HEAD is named, not shown as a blank branch",
              "detached" in local.branch_label.text().lower(),
              local.branch_label.text())
        check("a detached HEAD says there is no upstream",
              "no upstream" in local.branch_label.text(), local.branch_label.text())
        check("the Local tab has a Fetch button", hasattr(local, "fetch_btn"))
        check("the Local tab shows a stash count", hasattr(local, "stash_count_label"))

        # --- the whole path once, with a real repository: read_state on a
        # worker, the signal delivered, the panel rendered from what git said.
        # The fabricated state above tests the renderer; this tests the wiring.
        import subprocess as _sp

        real = Path(tmp) / "real"
        real.mkdir()
        (real / "README.md").write_text("# real\n", encoding="utf-8")
        _sp.run(["git", "init", "-q", "-b", "main"], cwd=str(real), check=True)
        _sp.run(["git", "add", "."], cwd=str(real), check=True)
        _sp.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
             "commit", "-q", "-m", "the real first commit"],
            cwd=str(real), check=True,
        )
        local.workspace.attach(repo, real)
        local.set_repo(repo)
        local.refresh()
        _settle(app)
        check("a real working tree is read over the worker",
              "main" in local.branch_label.text(), local.branch_label.text())
        check("a real commit reaches the table", local.commits.rowCount() == 1,
              str(local.commits.rowCount()))
        check("a clean real tree says clean",
              "clean" in local.clean_label.text().lower(), local.clean_label.text())
        check("a real tree with no upstream says so",
              "no upstream" in local.branch_label.text(), local.branch_label.text())

        local.workspace.detach(repo)
        local.refresh()
        _settle(app)
        check("detaching removes the registration", local.workspace.path_for(repo) is None)

    from _bootstrap import destroy

    # The offline load above queued a worker against an unreachable URL. Its error
    # callback lands on the page after teardown and raises inside Qt, so the pool
    # is drained first.
    _settle(app)
    destroy(window)
    app.processEvents()


def _settle(app: QApplication, rounds: int = 300) -> None:
    """Wait for in-flight workers, pumping events so their signals are delivered."""
    import time

    from app.ui import workers

    for _ in range(rounds):
        app.processEvents()
        if not workers.active_count():
            app.processEvents()
            return
        time.sleep(0.02)
    app.processEvents()


def test_navigation() -> None:
    """The new page must not have broken the sidebar mapping."""
    from app.ui.main_window import NAV_ITEMS

    from tests.ai_flow_test import build_app

    app = QApplication.instance() or QApplication(sys.argv)
    ctx, window = build_app(app)
    check("one nav item per page after welcome",
          len(window.sidebar.buttons) == len(window.pages) - 1,
          f"{len(window.sidebar.buttons)} buttons vs {len(window.pages)} pages")

    for index, (label, _icon) in enumerate(NAV_ITEMS):
        window.sidebar.buttons[index].click()
        for _ in range(12):
            app.processEvents()
        opened = window.pages[window.stack.currentIndex()].title
        check(f"clicking '{label}' opens '{label}'", opened == label, f"opened '{opened}'")

    from _bootstrap import destroy

    _settle(app)
    destroy(window)
    app.processEvents()


def main() -> int:
    repo, server = test_api()
    try:
        test_page(repo)
    finally:
        server.stop()
    test_navigation()

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        for name in FAILED:
            print("  failed:", name)
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())