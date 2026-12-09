"""Canonical portable sync target contracts shared by lock readers and writers."""

import hashlib
from pathlib import PurePosixPath

from ritebook.shared_kernel.portable_paths import validate_portable_relative_posix_path


def require_portable_sync_target(value: str) -> str:
    """Normalize an equivalent relative spelling and reject nonportable targets."""
    normalized = PurePosixPath(value).as_posix()
    if normalized.startswith("~"):
        msg = "sync target must be a portable relative POSIX path, not a home path"
        raise ValueError(msg)
    try:
        return validate_portable_relative_posix_path(normalized, field_name="Sync target").as_posix()
    except ValueError as err:
        msg = "sync target must be a safe portable relative POSIX path"
        raise ValueError(msg) from err


def sync_target_id(value: str) -> str:
    """Identify a canonical sync target without its machine-local root."""
    normalized = require_portable_sync_target(value)
    return f"sha256:{hashlib.sha256(normalized.encode('utf-8')).hexdigest()}"
