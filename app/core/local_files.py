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
