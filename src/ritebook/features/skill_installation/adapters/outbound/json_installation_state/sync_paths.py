"""Resolve the selected sync scope and its generated-state location."""

import os
import stat
from pathlib import Path, PurePosixPath

from ritebook.adapters.outbound.filesystem.user_requirements import (
    is_hardlink_alias,
    requirements_target_root,
    user_requirements_path,
)
from ritebook.features.skill_installation.adapters.outbound.safe_filesystem import absolute_path
from ritebook.features.skill_installation.application.dtos import (
    SyncPaths,
    require_portable_manifest_reference,
    target_comparison_parts,
)
from ritebook.features.skill_installation.application.dtos.target_path import LEGACY_PROJECT_STATE_DIRECTORY
from ritebook.features.skill_installation.application.errors import RequirementsReadError


def resolve_sync_paths(requirements_file: str, lockfile_path: str | None) -> SyncPaths:
    """Reserve user paths and keep project lockfile overrides independent."""
    user_manifest = user_requirements_path()
    user_lockfile = user_manifest.with_name("ritebook.lock")
    try:
        requested = Path(requirements_file).expanduser().absolute()
    except (OSError, RuntimeError) as err:
        msg = "unable to resolve the selected requirements file; check its path and permissions"
        raise RequirementsReadError(msg) from err
    user_scope = requested == user_manifest
    if user_scope:
        if lockfile_path is not None:
            msg = "user configuration uses ~/.config/ritebook.lock; --lockfile is for project sync"
            raise RequirementsReadError(msg)
        _validate_user_files(user_manifest, user_lockfile)
        requirements = user_manifest
        lockfile = user_lockfile
    else:
        requirements = _resolve_project_path(requested, label="requirements file")
        if any(_same_spelling(path, user_manifest) for path in (requested, requirements)) or _is_hardlink_alias(
            requirements, user_manifest
        ):
            msg = "select user requirements directly with skills sync --user, not through an alias"
            raise RequirementsReadError(msg)
        try:
            selected = (
                Path(lockfile_path).expanduser()
                if lockfile_path is not None
                else requirements.with_name("ritebook.lock")
            ).absolute()
        except (OSError, RuntimeError) as err:
            msg = "unable to resolve the selected sync lockfile; check its path and permissions"
            raise RequirementsReadError(msg) from err
        lockfile = _resolve_project_path(selected, label="sync lockfile")
        if _is_in_legacy_project_directory(absolute_path(selected), requirements) or _is_in_legacy_project_directory(
            lockfile, requirements
        ):
            msg = "project lockfile must be outside the legacy .ritebook directory"
            raise RequirementsReadError(msg)
        if any(
            _same_spelling(candidate, reserved)
            for candidate in (selected, lockfile)
            for reserved in (user_manifest, user_lockfile)
        ):
            msg = "project lockfile must not overwrite user configuration"
            raise RequirementsReadError(msg)
        if any(_is_hardlink_alias(lockfile, reserved) for reserved in (user_manifest, user_lockfile)):
            msg = "project lockfile must not select user configuration through a hard link"
            raise RequirementsReadError(msg)
    return SyncPaths(
        lockfile_path=str(lockfile),
        requirements_file=str(requirements),
        target_root=str(requirements_target_root(requirements)),
        requirements_reference=manifest_reference_for(requirements, lockfile),
        user_scope=user_scope,
    )


def _resolve_project_path(path: Path, *, label: str) -> Path:
    try:
        return path.resolve(strict=False)
    except (OSError, RuntimeError) as err:
        msg = f"unable to resolve the selected {label}; check its path and permissions"
        raise RequirementsReadError(msg) from err


def manifest_reference_for(requirements: Path, lockfile: Path) -> str:
    """Describe the selected manifest relative to its generated lockfile."""
    return require_portable_manifest_reference(PurePosixPath(os.path.relpath(requirements, lockfile.parent)).as_posix())


def _validate_user_files(manifest: Path, lockfile: Path) -> None:
    if any(parent.is_symlink() for parent in manifest.parents):
        msg = "user configuration directory must not use symbolic links"
        raise RequirementsReadError(msg)
    for path in (manifest, lockfile):
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError as err:
            if path == lockfile:
                continue
            msg = "user requirements file is missing; run ritebook skills init --user"
            raise RequirementsReadError(msg) from err
        except OSError as err:
            msg = f"user configuration cannot be accessed: {path.name}"
            raise RequirementsReadError(msg) from err
        if not stat.S_ISREG(mode):
            msg = f"user configuration must use regular files without symlinks: {path.name}"
            raise RequirementsReadError(msg)


def _same_spelling(path: Path, other: Path) -> bool:
    return target_comparison_parts(str(path)) == target_comparison_parts(str(other))


def _is_in_legacy_project_directory(path: Path, requirements: Path) -> bool:
    directory = requirements.with_name(LEGACY_PROJECT_STATE_DIRECTORY)
    parts = target_comparison_parts(str(directory))
    return target_comparison_parts(str(path))[: len(parts)] == parts


def _is_hardlink_alias(path: Path, reserved: Path) -> bool:
    try:
        return is_hardlink_alias(path, reserved)
    except OSError as err:
        msg = "unable to verify that project paths are separate from user configuration"
        raise RequirementsReadError(msg) from err
