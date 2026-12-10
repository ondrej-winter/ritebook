"""Target identities shared by installation state readers and writers."""

import hashlib
from pathlib import PurePosixPath
from unicodedata import normalize

from ritebook.shared_kernel.portable_paths import validate_portable_relative_posix_path
from ritebook.shared_kernel.text_safety import require_portable_text

LEGACY_PROJECT_STATE_DIRECTORY = ".ritebook"


def target_comparison_parts(path: str) -> tuple[str, ...]:
    """Compare path components under canonical Unicode equivalence and case folding."""
    # Decompose first so folding a combining character cannot change mark order.
    return tuple(normalize("NFC", normalize("NFD", part).casefold()) for part in PurePosixPath(path).parts)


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


def direct_target_id(canonical_target: str) -> str:
    """Identify a direct installation by its absolute, lexically normalized destination."""
    path = PurePosixPath(canonical_target)
    if not path.is_absolute() or path.as_posix() != canonical_target or not path.name or ".." in path.parts:
        msg = "direct ownership requires a canonical absolute target directory"
        raise ValueError(msg)
    require_portable_text(canonical_target, field_name="Canonical install target path")
    return f"sha256:{hashlib.sha256(canonical_target.encode('utf-8')).hexdigest()}"
