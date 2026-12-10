"""Read registry input without blocking on a non-regular file."""

from __future__ import annotations

import os
import stat
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def read_regular_file(path: Path, *, limit: int = -1) -> bytes:
    """Read a regular file, allowing path aliases but refusing special files."""
    _require_regular_file(path.stat().st_mode)
    # Check the opened descriptor as well; the path might have changed after stat.
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        _require_regular_file(os.fstat(descriptor).st_mode)
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            return stream.read(limit)
    finally:
        os.close(descriptor)


def _require_regular_file(mode: int) -> None:
    if not stat.S_ISREG(mode):
        msg = "registry input must be a regular file"
        raise OSError(msg)
