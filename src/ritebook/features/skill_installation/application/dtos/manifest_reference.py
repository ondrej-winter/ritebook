"""Portable stored manifest references for schema-v3 lockfiles."""

from ritebook.shared_kernel.portable_paths import validate_portable_relative_posix_path


def require_portable_manifest_reference(value: str) -> str:
    """Validate a relative reference without treating it as target authority.

    Leading parent segments record a manifest outside the lockfile directory.
    Contribution requires explicit manifest selection for that layout.
    """
    parts = value.split("/")
    start = next((index for index, part in enumerate(parts) if part != ".."), len(parts))
    validate_portable_relative_posix_path("/".join(parts[start:]), field_name="Lockfile requirements_file")
    return value
