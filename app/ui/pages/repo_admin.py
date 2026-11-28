"""Repository management: files, branches, tags, collaborators and webhooks.

The Repositories page lists repositories and handles their settings. This page
is the other half - what is actually inside one. GitHub splits this across a
handful of screens on the website; here it is one page with a repository picker
and a tab per concern, because switching repository should not mean switching
screen.

Everything is read from the API rather than guessed: a file's sha comes back
with the listing, so a delete or an overwrite always quotes the version it read.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...core.git import GitRepo
from ...core.local_files import TextDocument
from .. import workers
from ..dialogs import ask_save_discard_cancel, confirm
from ..widgets import (
    Card,
    PageHeader,
    button,
    label,
)
from .base import Page
from .repo_local import LocalTab

TABS = ["Files", "Branches", "Tags", "Collaborators", "Webhooks", "Local"]

#: Collaborator permissions, mapped to the values the API expects.
PERMISSIONS = {
    "read": "read",
    "triage": "triage",
    "write": "write",
    "maintain": "maintain",
    "admin": "admin",
}


class _Toolbar(QFrame):
    """Repository picker plus the actions that apply to the whole repository."""

    def __init__(self, page: "RepoAdminPage") -> None:
        super().__init__(page)
        self.setObjectName("CardFlat")
        self.page = page
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(10)

        self.repo = QComboBox()
        self.repo.setMinimumWidth(240)
        self.repo.currentIndexChanged.connect(page.on_repo_changed)
        row.addWidget(self.repo, 1)

        self.branch = QComboBox()
        self.branch.setMinimumWidth(150)
        self.branch.setToolTip("Branch to read from")
        self.branch.currentIndexChanged.connect(page.on_branch_changed)
        row.addWidget(self.branch)

        row.addWidget(button("Refresh", variant="ghost", icon="refresh", on_click=page.reload))
        row.addWidget(button("Open on GitHub", variant="ghost", icon="external",
                            on_click=page.open_in_browser))

    def selected_repo(self) -> str:
        return self.repo.currentText().strip()

    def selected_branch(self) -> str:
        return self.branch.currentText().strip()


class RepoAdminPage(Page):
    title = "Repository"
    subtitle = "Files, branches, tags, collaborators and webhooks."
    icon = "folder"

    def __init__(self, ctx: Any, parent: QWidget | None = None) -> None:
        super().__init__(ctx, parent)
        self.repo = ""
        self.branch = ""
        self.files: list[dict[str, Any]] = []
        self.branches: list[str] = []
        self.tags: list[dict[str, Any]] = []
        self.collaborators: list[dict[str, Any]] = []
        self.webhooks: list[dict[str, Any]] = []
        self.file_source = "github"
        self.local_files: list[dict[str, object]] = []
        self.local_document: TextDocument | None = None
        self.local_dirty = False
        self.local_diff_visible = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(14)

        self.header = PageHeader("Repository", "What is inside one of your repositories")
        self.header.add_action(
            button("Upload files", variant="primary", icon="upload", on_click=self.upload_files)
        )
        layout.addWidget(self.header)

        self.toolbar = _Toolbar(self)
        layout.addWidget(self.toolbar)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        layout.addWidget(self.tabs, 1)

        self._build_files_tab()
        self._build_branches_tab()
        self._build_tags_tab()
        self._build_collaborators_tab()
        self._build_webhooks_tab()
        self._build_local_tab()

        self.status = label("", "faint")
        layout.addWidget(self.status)

    # ------------------------------------------------------------- lifecycle
    def on_show(self) -> None:
        if self.ctx.signed_in and not self.repo:
            self._load_repo_list()

    def _load_repo_list(self) -> None:
        if self.ctx.repos:
            self._fill_repo_combo()
            return
        self.notify("Loading repositories…")
        workers.run(
            "admin-repos",
            lambda: self.ctx.github.list_repos(),
            on_result=lambda repos: self._fill_repo_combo(repos),
            on_error=lambda message: self.notify(message, "error"),
        )

    def _fill_repo_combo(self, repos: list[Any] | None = None) -> None:
        names = (
            [r.full_name for r in repos]
            if repos is not None
            else [r.full_name for r in self.ctx.repos]
        )
        current = self.toolbar.selected_repo()
        self.toolbar.repo.blockSignals(True)
        self.toolbar.repo.clear()
        self.toolbar.repo.addItems(sorted(names))
        self.toolbar.repo.blockSignals(False)
        if current and current in names:
            self.toolbar.repo.setCurrentText(current)
        if names:
            self.toolbar.selected_repo()
            self.reload()

    def on_repo_changed(self) -> None:
        self.repo = self.toolbar.selected_repo()
        self.reload()

    def on_branch_changed(self) -> None:
        self.branch = self.toolbar.selected_branch()
        self.reload()

    def reload(self) -> None:
        if not self.require_auth():
            return
        if not self.repo:
            self.notify("Choose a repository first.", "warning")
            return
        self.status.setText("Loading…")
        self._load_branches()

    def _load_branches(self) -> None:
        workers.run(
            "admin-branches",
            lambda: self.ctx.github.list_branches(self.repo),
            on_result=self._on_branches,
            on_error=lambda message: self.status.setText(""),
        )

    def _on_branches(self, branches: list[str]) -> None:
        self.branches = branches
        current = self.toolbar.selected_branch()
        box = self.toolbar.branch
        box.blockSignals(True)
        box.clear()
        box.addItems(branches)
        if current in branches:
            box.setCurrentText(current)
        box.blockSignals(False)
        self.branch = box.currentText().strip()
        self._load_all()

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

    # ------------------------------------------------------------------ files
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
        self.file_filter = QLineEdit()
        self.file_filter.setPlaceholderText("Filter by path…")
        self.file_filter.textChanged.connect(self._render_files)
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
        self.file_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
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
        self.detail_body.textChanged.connect(self._mark_local_dirty)
        layout.addWidget(split, 1)
        self.tabs.addTab(page, "Files")

        self.github_bar.show()
        self.local_bar.hide()
        self.local_setup.hide()

    def _on_source_changed(self, _index: int) -> None:
        self.file_source = self.source_mode.currentText().lower()
        github = self.file_source == "github"
        self.github_bar.setVisible(github)
        self.local_bar.setVisible(not github)
        self.commit_row.setVisible(not github)
        self.local_branch_row.setVisible(not github)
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
            if not github:
                self._load_local_branches()

    def workspace_path(self) -> Path | None:
        if not self.repo:
            return None
        return self.local.workspace.path_for(self.repo)

    def goto_local_tab(self) -> None:
        self.tabs.setCurrentIndex(self.tabs.count() - 1)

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
            on_result=lambda _output: (
                self.notify("Staged." if stage else "Unstaged.", "success"),
                self._load_files(),
            ),
            on_error=lambda message: self.notify(message, "error"),
        )

    def discard_local_file(self) -> None:
        path = self._selected_local_path()
        repo = self._local_repo()
        if not path or repo is None:
            self.notify("Choose a file first.", "warning")
            return
        if not confirm(
            self,
            "Discard changes",
            f"Discard all local changes to {path}?",
            accept_text="Discard",
            danger=True,
        ):
            return

        def task() -> str:
            return repo.discard(path)

        workers.run(
            "admin-local-discard",
            task,
            on_result=lambda _output: (
                self.notify("Discarded.", "success"),
                self._load_files(),
                self._open_local_file(path),
            ),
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
            self,
            "Amend the last commit",
            "Amending rewrites the last commit. Continue?",
            accept_text="Amend",
            danger=True,
        ):
            return
        push = self.push_after_check.isChecked()

        def push_then_finish(output: str) -> str:
            repo.push()
            return output

        def finish(_output: str) -> None:
            self.commit_message.clear()
            self.amend_check.setChecked(False)
            self.notify("Committed.", "success")
            self._load_files()
            self.local.refresh()

        work = (
            (lambda: push_then_finish(repo.commit(message, amend=amend)))
            if push
            else (lambda: repo.commit(message, amend=amend))
        )
        workers.run(
            "admin-local-commit",
            work,
            on_result=finish,
            on_error=lambda message: self.notify(message, "error"),
        )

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

    def _on_files(self, files: list[dict[str, Any]]) -> None:
        self.files = files
        self._render_files()
        self.status.setText(f"{len(files)} file(s) on {self.branch or 'the default branch'}")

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
            on_result=lambda _output: (
                self.notify(f"Switched to {name}.", "success"),
                self._load_files(),
                self._load_local_branches(),
                self.local.refresh(),
            ),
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
            on_result=lambda _output: (
                self.new_local_branch.clear(),
                self.notify(f"Created {name}.", "success"),
                self._load_local_branches(),
            ),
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
            on_result=lambda _output: (
                self.notify("Stashed.", "success"),
                self._load_files(),
                self._load_local_branches(),
            ),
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
            on_result=lambda _output: (
                self.notify("Stash applied.", "success"),
                self._load_files(),
                self._load_local_branches(),
            ),
            on_error=lambda message: self.notify(message, "error"),
        )

    def drop_local_stash(self) -> None:
        repo = self._local_repo()
        if repo is None or self.local_stashes.currentIndex() < 0:
            self.notify("There is no stash to drop.", "warning")
            return
        if not confirm(
            self, "Drop stash", "Delete this stash permanently?",
            accept_text="Drop", danger=True,
        ):
            return
        index = self.local_stashes.currentIndex()

        def task() -> str:
            return repo.stash_drop(index)

        workers.run(
            "admin-local-stash-drop",
            task,
            on_result=lambda _output: (
                self.notify("Stash dropped.", "success"),
                self._load_local_branches(),
            ),
            on_error=lambda message: self.notify(message, "error"),
        )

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
        self.detail_path.setText(path)
        self.detail_size.setText(f"{_human(int(entry.get('size') or 0))}")
        workers.run(
            "admin-file-read",
            lambda: self.ctx.github.get_file(self.repo, path, self.branch),
            on_result=lambda text: self.detail_body.setPlainText(text or ""),
            on_error=lambda message: self.notify(message, "error"),
        )

    def _mark_local_dirty(self) -> None:
        if self.file_source == "local" and self.local_document is not None:
            if not self.detail_body.isReadOnly():
                self.local_dirty = True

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
        self.detail_size.setText(_human(int(entry.get("size") or 0)) if entry else "")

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

    # --------------------------------------------------------------- branches
    def _build_branches_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.new_branch = QLineEdit()
        self.new_branch.setPlaceholderText("New branch name")
        bar.addWidget(self.new_branch, 1)
        bar.addWidget(button("Create", variant="primary", icon="plus",
                            on_click=self.create_branch))
        layout.addLayout(bar)

        self.branch_list = QListWidget()
        self.branch_list.itemDoubleClicked.connect(lambda _item: self._use_branch())
        layout.addWidget(self.branch_list, 1)
        self.tabs.addTab(page, "Branches")

    def _load_branches_only(self) -> None:
        self.branch_list.clear()
        for name in self.branches:
            item = QListWidgetItem(name)
            if name == self.branch:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.branch_list.addItem(item)
        self.status.setText(f"{len(self.branches)} branch(es)")

    def _use_branch(self) -> None:
        item = self.branch_list.currentItem()
        if item:
            self.toolbar.branch.setCurrentText(item.text())
            self.notify(f"Switched to {item.text()}.")

    def create_branch(self) -> None:
        name = self.new_branch.text().strip()
        if not self.repo:
            self.notify("Choose a repository first.", "warning")
            return
        if not name:
            self.notify("A branch name is required.", "warning")
            return
        workers.run(
            "admin-branch-create",
            lambda: self.ctx.github.create_branch(self.repo, name, self.branch),
            on_result=lambda _r: (
                self.new_branch.clear(),
                self.notify(f"Created {name}.", "success"),
                self._load_branches(),
            ),
            on_error=lambda message: self.notify(message, "error"),
        )

    # ------------------------------------------------------------------- tags
    def _build_tags_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        self.tag_table = QTableWidget(0, 2)
        self.tag_table.setHorizontalHeaderLabels(["Tag", "Commit"])
        self.tag_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self.tag_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.tag_table)
        self.tabs.addTab(page, "Tags")

    def _load_tags(self) -> None:
        workers.run(
            "admin-tags",
            lambda: self.ctx.github.list_tags(self.repo),
            on_result=self._on_tags,
            on_error=lambda message: self.notify(message, "error"),
        )

    def _on_tags(self, tags: list[dict[str, Any]]) -> None:
        self.tags = tags
        self.tag_table.setRowCount(len(tags))
        for row, tag in enumerate(tags):
            self.tag_table.setItem(row, 0, QTableWidgetItem(str(tag.get("name") or "")))
            self.tag_table.setItem(row, 1, QTableWidgetItem(str(tag.get("sha") or "")[:12]))
        self.status.setText(f"{len(tags)} tag(s)")

    # ---------------------------------------------------------- collaborators
    def _build_collaborators_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.who = QLineEdit()
        self.who.setPlaceholderText("username")
        bar.addWidget(self.who, 1)
        self.permission = QComboBox()
        self.permission.addItems(list(PERMISSIONS))
        bar.addWidget(self.permission)
        bar.addWidget(button("Add", variant="primary", icon="plus", on_click=self.add_collaborator))
        # remove_collaborator reads the selected row, so it sits beside the list
        # rather than beside the fields it does not use.
        bar.addWidget(button("Remove", variant="ghost", icon="trash",
                            on_click=self.remove_collaborator))
        layout.addLayout(bar)

        self.people = QListWidget()
        layout.addWidget(self.people, 1)
        self.tabs.addTab(page, "Collaborators")

    def _load_collaborators(self) -> None:
        workers.run(
            "admin-collabs",
            lambda: self.ctx.github.list_collaborators(self.repo),
            on_result=self._on_collaborators,
            on_error=lambda message: self.notify(message, "error"),
        )

    def _on_collaborators(self, people: list[dict[str, Any]]) -> None:
        self.collaborators = people
        self.people.clear()
        for person in people:
            login = str(person.get("login") or "")
            permissions = person.get("permissions") or {}
            level = next(
                (name for name, key in PERMISSIONS.items() if permissions.get(key)), "read"
            )
            item = QListWidgetItem(f"{login}  —  {level}")
            item.setData(Qt.ItemDataRole.UserRole, login)
            self.people.addItem(item)
        self.status.setText(f"{len(people)} collaborator(s)")

    def add_collaborator(self) -> None:
        login = self.who.text().strip()
        if not login:
            self.notify("A username is required.", "warning")
            return
        level = self.permission.currentText()
        workers.run(
            "admin-collab-add",
            lambda: self.ctx.github.add_collaborator(self.repo, login, PERMISSIONS[level]),
            on_result=lambda _r: (
                self.who.clear(),
                self.notify(f"Added {login} as {level}.", "success"),
                self._load_collaborators(),
            ),
            on_error=lambda message: self.notify(message, "error"),
        )

    def remove_collaborator(self) -> None:
        item = self.people.currentItem()
        if item is None:
            self.notify("Select someone first.", "warning")
            return
        login = item.data(Qt.ItemDataRole.UserRole)
        if not confirm(
            self,
            f"Remove {login}?",
            "They lose access to this repository immediately.",
            accept_text="Remove",
            danger=True,
        ):
            return
        workers.run(
            "admin-collab-remove",
            lambda: self.ctx.github.remove_collaborator(self.repo, login),
            on_result=lambda _r: (
                self.notify(f"Removed {login}.", "success"),
                self._load_collaborators(),
            ),
            on_error=lambda message: self.notify(message, "error"),
        )

    # ---------------------------------------------------------------- webhooks
    def _build_webhooks_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(label("Hooks are read-only here; create them on GitHub.", "dim"))
        bar.addStretch(1)
        bar.addWidget(button("Refresh", variant="ghost", icon="refresh",
                            on_click=lambda: self._load_webhooks()))
        layout.addLayout(bar)

        self.hooks = QListWidget()
        layout.addWidget(self.hooks, 1)
        self.tabs.addTab(page, "Webhooks")

    def _load_webhooks(self) -> None:
        workers.run(
            "admin-hooks",
            lambda: self.ctx.github.list_hooks(self.repo),
            on_result=self._on_webhooks,
            on_error=lambda message: self.notify(message, "error"),
        )

    def _on_webhooks(self, hooks: list[dict[str, Any]]) -> None:
        self.webhooks = hooks
        self.hooks.clear()
        for hook in hooks:
            events = ", ".join(str(e) for e in (hook.get("events") or [])) or "—"
            item = QListWidgetItem(f"{hook.get('name') or '(no name)'}   ·   {events}")
            item.setToolTip(str(hook.get("config", {}).get("url", "")))
            self.hooks.addItem(item)
        self.status.setText(f"{len(hooks)} webhook(s)")

    # ------------------------------------------------------------------- local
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

    # ---------------------------------------------------------------- actions
    def upload_files(self) -> None:
        window = self.window()
        if hasattr(window, "focus_repos"):
            window.focus_repos(self.repo)

    def open_in_browser(self) -> None:
        import webbrowser

        if self.repo:
            webbrowser.open(f"https://github.com/{self.repo}")


def _human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"