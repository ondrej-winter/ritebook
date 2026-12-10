"""Persist directory entries for registry and cache replacements on POSIX."""

import os
from pathlib import Path


def sync_directory(path: Path) -> None:
    """Make completed changes to directory entries durable."""
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def ensure_durable_directory(path: Path) -> None:
    """Persist new ancestors and the last existing directory entry on retry."""
    if path.is_dir():
        # A previous process may have stopped between mkdir and syncing its parent.
        sync_directory(path.absolute().parent)
        return
    ensure_durable_directory(path.parent)
    path.mkdir(exist_ok=True)
    sync_directory(path.parent)
