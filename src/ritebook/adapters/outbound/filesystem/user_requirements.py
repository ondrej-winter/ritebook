"""Filesystem location reserved for personal skill requirements."""

import os
import stat
from pathlib import Path


def user_requirements_path() -> Path:
    """Return the user manifest path without following symlinks."""
    return Path.home() / ".config" / "ritebook.toml"


def requirements_target_root(manifest: Path) -> Path:
    """Anchor a personal manifest at home and other manifests beside the file."""
    user_manifest = user_requirements_path()
    return user_manifest.parents[1] if manifest == user_manifest else manifest.parent


def is_hardlink_alias(path: Path, reserved: Path) -> bool:
    """Check whether an existing file aliases a reserved file without following either leaf."""
    try:
        selected = path.stat(follow_symlinks=False)
        return (
            stat.S_ISREG(selected.st_mode)
            and selected.st_nlink > 1
            and os.path.samestat(selected, reserved.stat(follow_symlinks=False))
        )
    except (FileNotFoundError, NotADirectoryError):
        return False
