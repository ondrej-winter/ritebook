"""Filesystem location reserved for personal skill requirements."""

from pathlib import Path


def user_requirements_path() -> Path:
    """Return the user manifest path without following symlinks."""
    return Path.home() / ".config" / "ritebook.toml"


def requirements_target_root(manifest: Path) -> Path:
    """Anchor a personal manifest at home and other manifests beside the file."""
    user_manifest = user_requirements_path()
    return user_manifest.parents[1] if manifest == user_manifest else manifest.parent
