"""Read-only workspace snapshots and compact, portable change summaries."""

from __future__ import annotations

import difflib
import hashlib
import os
import stat
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

_METADATA = frozenset({
    ".git", ".relaybench", "__pycache__", ".pytest_cache",
    ".aider.input.history", ".aider.chat.history.md", ".aider.llm.history", ".aider.tags.cache.v4",
})
_MAX_TEXT_BYTES = 16_384
MAX_DIFF_CHARS = 16_384


@dataclass(frozen=True, slots=True)
class FileSnapshot:
    digest: bytes
    text: str | None


@dataclass(frozen=True, slots=True)
class WorkspaceDiff:
    added: list[str]
    changed: list[str]
    deleted: list[str]
    unified_diff: str
    truncated: bool


def _is_link(path: Path, info: os.stat_result) -> bool:
    return path.is_symlink() or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def workspace_files(workspace: Path) -> Iterator[Path]:
    """Yield only regular files, ignoring metadata and links, including Windows junctions."""
    if not workspace.exists() or _is_link(workspace, workspace.lstat()):
        return
    for directory, dirs, files in os.walk(workspace, followlinks=False):
        root = Path(directory)
        dirs[:] = sorted(
            name for name in dirs
            if name not in _METADATA and not _is_link(root / name, (root / name).lstat())
        )
        for name in sorted(files):
            if name not in _METADATA:
                path = root / name
                info = path.lstat()
                if stat.S_ISREG(info.st_mode) and not _is_link(path, info):
                    yield path


def _decode_text(data: bytes) -> str | None:
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def snapshot(workspace: Path) -> dict[str, FileSnapshot]:
    files = {}
    for path in workspace_files(workspace):
        with path.open("rb") as stream:
            head = stream.read(_MAX_TEXT_BYTES + 1)
            digest = hashlib.sha256(head)
            for block in iter(lambda: stream.read(65_536), b""):
                digest.update(block)
        text = _decode_text(head) if len(head) <= _MAX_TEXT_BYTES else None
        files[path.relative_to(workspace).as_posix()] = FileSnapshot(digest.digest(), text)
    return files


def workspace_diff(
    before: dict[str, FileSnapshot],
    after: dict[str, FileSnapshot],
    redact: Callable[[str], str],
) -> WorkspaceDiff:
    added = sorted(after.keys() - before.keys())
    deleted = sorted(before.keys() - after.keys())
    changed = sorted(path for path in before.keys() & after.keys() if before[path].digest != after[path].digest)
    chunks: list[str] = []
    size = 0
    truncated = False
    empty = FileSnapshot(b"", "")

    for path in sorted(added + changed + deleted):
        old, new = before.get(path, empty), after.get(path, empty)
        label = redact(path).replace("\r", r"\r").replace("\n", r"\n")
        if old.text is None or new.text is None:
            lines: Iterator[str] = iter([f"Binary or large file: {label}\n"])
        else:
            lines = difflib.unified_diff(
                # Keep line endings for matching so an end-of-file newline change is visible.
                redact(old.text).splitlines(keepends=True),
                redact(new.text).splitlines(keepends=True),
                fromfile=f"a/{label}" if path in before else "/dev/null",
                tofile=f"b/{label}" if path in after else "/dev/null",
            )
        for line in lines:
            if not line.endswith("\n"):
                line += "\n\\ No newline at end of file\n"
            size += len(line)
            if size > MAX_DIFF_CHARS:
                truncated = True
                break
            chunks.append(line)
        if truncated:
            break
    return WorkspaceDiff(
        added=[redact(path) for path in added],
        changed=[redact(path) for path in changed],
        deleted=[redact(path) for path in deleted],
        unified_diff="".join(chunks),
        truncated=truncated,
    )
