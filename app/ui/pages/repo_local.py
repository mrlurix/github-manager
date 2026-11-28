"""The Local tab: what this repository looks like on disk, and how to sync it.

Three states, and the tab shows exactly one of them:

  - git is not installed, so nothing local is possible;
  - no working tree is registered, so the user clones or attaches one;
  - a working tree is registered, so its status, commits and sync buttons.

Reading happens on a worker thread. A git command is fast, but "fast" is not
"instant", and the rule in this application is that the interface never waits
on a process.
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

#: Git's own download page, offered when git is missing rather than leaving the
#: user to guess what to install.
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
            "stashes": repository.stashes(),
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
        self.stash_count_label = label("", "faint")
        self.path_label = label("", "mono")
        self.path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.status_card.body.addWidget(self.branch_label)
        self.status_card.body.addWidget(self.sync_label)
        self.status_card.body.addWidget(self.clean_label)
        self.status_card.body.addWidget(self.stash_count_label)
        self.status_card.body.addWidget(self.path_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.pull_btn = button("Pull", variant="primary", icon="download", on_click=self.pull)
        self.push_btn = button("Push", variant="ghost", icon="upload", on_click=self.push)
        self.fetch_btn = button("Fetch", variant="ghost", icon="refresh", on_click=self.fetch)
        self.detach_btn = button("Detach", variant="ghost", icon="x", on_click=self.detach)
        actions.addWidget(self.pull_btn)
        actions.addWidget(self.push_btn)
        actions.addWidget(self.fetch_btn)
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
        if not full_name:
            return
        try:
            self.destination.setText(
                f"A clone would go to {clone_destination(full_name)}"
            )
        except RegistryError:
            # A name the API sent that cannot be a folder name. Saying so beats
            # crashing the tab on a name nobody expected.
            self.destination.setText(
                "This repository's name cannot be used as a folder name."
            )

    def refresh(self) -> None:
        if not self.repo:
            self._show_nothing()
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
            # The folder was moved, or had its .git removed, since it was
            # registered. Forgetting it is honest; pretending it works is not.
            self.workspace.detach(self.repo)
            self._show_chooser()
            self.page.notify("That folder is no longer a git repository.", "warning")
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

        stashes = state.get("stashes") or []
        self.stash_count_label.setText(
            f"{len(stashes)} stash(es)" if stashes else "No stashes"
        )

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
            self.fetch_btn,
            self.detach_btn,
        ):
            widget.setEnabled(not active)
        # Clearing on the way out matters: a finished clone must not leave
        # "Cloning into …" sitting in the page's status line for ever.
        self.page.status.setText(text if active else "")

    def clone_here(self) -> None:
        if not self.repo or self.git is None:
            return
        try:
            destination = clone_destination(self.repo)
        except RegistryError as exc:
            self.page.notify(str(exc), "error")
            return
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

    def fetch(self) -> None:
        self._run("fetch", "Fetching…", lambda repo: repo.fetch(), "Fetched.")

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
