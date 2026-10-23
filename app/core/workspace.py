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
